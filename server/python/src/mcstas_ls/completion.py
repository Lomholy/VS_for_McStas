"""Completion support, ported from server/src/methods/textDocument/completion.ts.

Behaves the same as the TS version:

  - inside a `COMPONENT(...)` parameter list, offers that component's
    parameters;
  - otherwise offers component-insertion snippets, DECLARE-block variables,
    and DEFINE INSTRUMENT parameters;
  - fuzzy-filters the aggregated list against the user's typed prefix.

The fuzzy matching itself is not a byte-for-byte port: the TS server uses
the `fuzzy-search` npm package, this uses `rapidfuzz` (see PLAN.md). Ranking
and cutoffs will differ in the margins even though both approaches are
"fuzzy label/detail matching."
"""

from __future__ import annotations

import re
from typing import Any, Callable

from lsprotocol import types as lsp
from rapidfuzz import fuzz, utils

from .data import get_components
from .parse_helpers import (
    column,
    extract_identifier_from_declarator,
    line_span,
    looks_like_function_prototype,
    paren_contents,
    remove_top_level_initializer,
    split_top_level_by,
    strip_comments_and_strings,
)

_BASE_SUGGESTIONS: list[dict[str, Any]] = [
    {"label": "COMPONENT", "detail": "keyword", "documentation": "Begins a new component block"},
    {"label": "ABSOLUTE", "detail": "keyword", "documentation": "Use ABSOLUTE as the reference coordinate system"},
    {
        "label": "RELATIVE",
        "detail": "keyword",
        "documentation": "The following component or keyword will be the coordinate system used for computing this components coordinate system",
    },
    {"label": "PREVIOUS", "detail": "keyword", "documentation": "Use the previous component as the reference coordinate system"},
]

_DEFINE_INSTRUMENT_RE = re.compile(r"\bDEFINE\s+INSTRUMENT\s+\w+\s*\(")
_DECLARE_BLOCK_RE = re.compile(r"\bDECLARE\s*%\{(.*?)%\}", re.DOTALL)
_TYPEDEF_RE = re.compile(r"\btypedef\b")
_PREPROCESSOR_RE = re.compile(r"^\s*#")
_VOID_ONLY_RE = re.compile(r"^\s*\bvoid\b\s*$")
_COMPONENT_HEAD_RE = re.compile(r"COMPONENT\s+[A-Za-z_]\w*\s*=\s*([A-Za-z_]\w*)\s*$")
_TRAILING_WORD_RE = re.compile(r"(\w*)$")
_TYPED_COMPONENT_HEAD_RE = re.compile(r"\bCOMPONENT\s+\w+\s*=\s*\w*$")
_TYPED_COMPONENT_KEYWORD_RE = re.compile(r"\bCOMPONENT\s+\w*$")
_SECTION_RE = re.compile(r"\b(?:DECLARE|USERVARS|INITIALIZE|TRACE|SAVE|FINALLY|END)\b")


def _in_trace(before_cursor: str) -> bool:
    sections = _SECTION_RE.findall(strip_comments_and_strings(before_cursor))
    return bool(sections) and sections[-1] == "TRACE"


def get_input_parameters(content: str) -> list[str]:
    params: list[str] = []
    clean = strip_comments_and_strings(content)
    for m in _DEFINE_INSTRUMENT_RE.finditer(clean):
        for piece in split_top_level_by(paren_contents(clean, m.end()), ","):
            p = piece.strip()
            if not p or p == "..." or _VOID_ONLY_RE.match(p):
                continue
            p = remove_top_level_initializer(p).strip()
            if not p:
                continue
            name = extract_identifier_from_declarator(p)
            if name and name not in params:
                params.append(name)
    return params


def get_declared_variables(content: str) -> list[str]:
    variables: list[str] = []
    for m in _DECLARE_BLOCK_RE.finditer(strip_comments_and_strings(content)):
        for raw_stmt in split_top_level_by(m.group(1), ";"):
            stmt = raw_stmt.strip()
            if not stmt:
                continue
            if _PREPROCESSOR_RE.match(stmt):
                continue
            if _TYPEDEF_RE.search(stmt):
                continue
            # Braces outside an initializer mean a struct/union/enum body
            if "{" in remove_top_level_initializer(stmt):
                continue
            if looks_like_function_prototype(stmt):
                continue

            for raw_decl in split_top_level_by(stmt, ","):
                decl = remove_top_level_initializer(raw_decl).strip()
                if not decl:
                    continue
                name = extract_identifier_from_declarator(decl)
                if name and name not in variables:
                    variables.append(name)
    return variables


def get_component_context(content: str, offset: int) -> tuple[bool, str | None]:
    """Detect whether `offset` sits inside a `COMPONENT ... = Type(...)`
    parameter list, and if so, which `Type`.
    """
    before = strip_comments_and_strings(content[:offset])
    depth = 0
    # Walk back to the innermost unclosed "(" and check it opens a component's parameter list
    for i in range(len(before) - 1, -1, -1):
        if before[i] == ")":
            depth += 1
        elif before[i] == "(":
            if depth == 0:
                head = _COMPONENT_HEAD_RE.search(before[:i])
                return (True, head.group(1)) if head else (False, None)
            depth -= 1
    return False, None


def _extract_prefix(line_until_cursor: str) -> str:
    # Equivalent to the TS `lineUntilCursor.replace(/.*\W(.*?)/, "$1")`:
    # that pattern, run through backtracking, ends up matching everything up
    # to and including the last non-word character and replacing it with an
    # empty capture, which -- for every input -- is the same as just taking
    # the trailing run of word characters.
    match = _TRAILING_WORD_RE.search(line_until_cursor)
    return match.group(1) if match else line_until_cursor


def _snippet_head(before_cursor: str) -> str:
    """Return the part of `COMPONENT $0 = ` that the comment-stripped text
    before the cursor does not already end with (it may span lines).
    """
    if _TYPED_COMPONENT_HEAD_RE.search(before_cursor):
        return ""
    if _TYPED_COMPONENT_KEYWORD_RE.search(before_cursor):
        return "$0 = "
    return "COMPONENT $0 = "


def _component_snippet_item(key: str, spec: dict[str, Any], head: str = "COMPONENT $0 = ") -> dict[str, Any]:
    param_missing_default = False
    insert_lines = [f"{head}{key}(\n"]

    doc_lines = []
    for name in spec["parameter_names"]:
        ptype = spec["parameter_types"][name]
        unit = spec["parameter_units"][name]
        default_val = spec["parameter_defaults"].get(name)
        if default_val is None:
            insert_lines.append(f"    {name} = ,\n")
            param_missing_default = True
        comment = spec["parameter_comments"][name]
        doc_lines.append(f"{ptype} {name} [{unit}] = {default_val} | {comment} \n\n")

    insert_text = "".join(insert_lines)
    if param_missing_default:
        insert_text = insert_text[:-2]
    insert_text += "\n)\nAT (0,0,0) RELATIVE PREVIOUS\n"

    return {
        "label": key,
        "detail": f"{key} From Category: {spec['category']}",
        "documentation": "".join(doc_lines),
        "insertText": insert_text,
        "insertTextFormat": lsp.InsertTextFormat.Snippet,
        "kind": lsp.CompletionItemKind.Snippet,
    }


def _dedupe_by_label(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    seen: dict[str, dict[str, Any]] = {}
    for item in items:
        seen.setdefault(item["label"], item)
    return list(seen.values())


def _fuzzy_filter(items: list[dict[str, Any]], query: str, limit: int = 500) -> list[dict[str, Any]]:
    # Score label and detail separately and take the better of the two,
    # rather than scoring one "label + detail" string: concatenating them
    # dilutes short/ambiguous queries (e.g. "Ar") enough that an unrelated
    # item can coincidentally score the same as the intended match, and
    # which one then wins that tie is an internal rapidfuzz implementation
    # detail -- one that silently changed between rapidfuzz releases and
    # broke this exact case (component snippets' detail text repeats their
    # label, e.g. "Arm" / "Arm From Category: optics", which is exactly
    # the kind of string that dilutes worst).
    scored: list[tuple[float, dict[str, Any]]] = []
    for item in items:
        label_score = fuzz.WRatio(query, item["label"], processor=utils.default_process)
        detail = item.get("detail")
        score = max(label_score, fuzz.WRatio(query, detail, processor=utils.default_process)) if detail else label_score
        if score >= 1:
            scored.append((score, item))

    # Ties go to labels starting with the query, then to insertion order
    # (stable sort), so ranking doesn't depend on rapidfuzz's tie-breaking.
    scored.sort(key=lambda pair: (pair[0], pair[1]["label"].lower().startswith(query.lower())), reverse=True)

    out: list[dict[str, Any]] = []
    for idx, (_score, item) in enumerate(scored[:limit]):
        entry = dict(item)
        entry["filterText"] = entry["label"]
        entry["sortText"] = str(idx).zfill(6)
        entry["preselect"] = idx == 0
        out.append(entry)
    return out


def build_completion_items(
    content: str, line: int, character: int, num_units: Callable[[str], int] = lambda ch: 1
) -> list[dict[str, Any]]:
    """Pure logic behind the `completion` feature handler: build the ranked
    completion item list for `content` at the given cursor position, without
    touching pygls/lsprotocol types directly (keeps this unit-testable).
    `num_units` counts the client's position code units per character.
    """
    line_start, line_end = line_span(content, line)
    line_text = content[line_start:line_end]
    col = column(line_text, character, num_units)
    line_until_cursor = line_text[:col]
    current_prefix = _extract_prefix(line_until_cursor)

    declared_variables = get_declared_variables(content)
    input_parameters = get_input_parameters(content)

    offset = line_start + col
    in_component_block, component_type = get_component_context(content, offset)
    # Only a component's "(" opens a list: nothing useful follows "AT (" or a C call's "("
    if not in_component_block and line_until_cursor.endswith("("):
        return []

    components = get_components()
    spec = components.get(component_type) if in_component_block else None
    variables = [
        {"label": v, "detail": "Parameter from DECLARE section", "kind": lsp.CompletionItemKind.Variable}
        for v in declared_variables
    ] + [
        {"label": p, "detail": "INSTRUMENT input parameter", "kind": lsp.CompletionItemKind.Variable}
        for p in input_parameters
    ]

    if isinstance(spec, dict) and not _in_parameter_value(content, offset):
        # Typing a parameter name inside Type(...): only that component's parameters
        aggregated = [
            {
                "label": name,
                "detail": f"{name} is a parameter for {component_type}",
                "documentation": spec["parameter_comments"][name],
                "kind": lsp.CompletionItemKind.Property,
            }
            for name in spec["parameter_names"]
        ]
    elif in_component_block or not _in_trace(content[:offset]):
        # A parameter value, a component without data, or outside TRACE: the instrument's variables
        aggregated = variables
    else:
        head = _snippet_head(strip_comments_and_strings(content[:offset]))
        aggregated = list(_BASE_SUGGESTIONS)
        for key, comp in components.items():
            if isinstance(comp, dict):
                aggregated.append(_component_snippet_item(key, comp, head))
            else:
                aggregated.append({"label": key, "detail": "McStas component", "documentation": comp})
        aggregated += variables

    items = _dedupe_by_label(aggregated)

    query = current_prefix.strip()
    if query:
        return _fuzzy_filter(items, query)
    # Without a sortText, editors sort by label and the order above is lost
    return [{**item, "sortText": str(idx).zfill(6)} for idx, item in enumerate(items[:500])]


def _in_parameter_value(content: str, offset: int) -> bool:
    """True if the cursor is after `name =` in the current parameter of a component call."""
    depth = 0
    for ch in reversed(strip_comments_and_strings(content[:offset])):
        if ch in ")]}":
            depth += 1
        elif ch in "([{":
            if depth == 0:
                return False
            depth -= 1
        elif depth == 0 and ch == ",":
            return False
        elif depth == 0 and ch == "=":
            return True
    return False


def _to_completion_item(item: dict[str, Any]) -> lsp.CompletionItem:
    return lsp.CompletionItem(
        label=item["label"],
        detail=item.get("detail"),
        documentation=item.get("documentation"),
        insert_text=item.get("insertText"),
        insert_text_format=item.get("insertTextFormat"),
        kind=item.get("kind"),
        filter_text=item.get("filterText"),
        sort_text=item.get("sortText"),
        preselect=item.get("preselect"),
    )


def completion(ls, params: lsp.CompletionParams) -> lsp.CompletionList | None:
    document = ls.workspace.get_text_document(params.text_document.uri)
    content = document.source
    if not content:
        return None

    items = build_completion_items(
        content, params.position.line, params.position.character, document.position_codec.client_num_units
    )
    return lsp.CompletionList(is_incomplete=True, items=[_to_completion_item(it) for it in items])
