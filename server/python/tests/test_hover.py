import time
from types import SimpleNamespace

from lsprotocol import types as lsp
from pygls.workspace import TextDocument

from mcstas_ls.data import get_components
from mcstas_ls.hover import build_component_hover_markdown, find_hovered_component, hover


BLOCKS = """DEFINE INSTRUMENT t(L=1)
TRACE
COMPONENT src = Source_simple(
    radius = 0.1, // beam size
    dist = L)
AT (0,0,0) RELATIVE PREVIOUS

SPLIT 10 COMPONENT s = Slit(xwidth = 0.01)
WHEN (L > 0) AT (0,0,1) RELATIVE src
ROTATED (0,0,0) RELATIVE src
EXTEND %{
  double x = 1;
%}
END
"""


def _at(doc, needle):
    """(line, character) of the first character of `needle` in `doc`."""
    before = doc[: doc.index(needle)]
    return before.count("\n"), len(before) - before.rfind("\n") - 1


def test_find_hovered_component_matches_anywhere_in_the_block():
    for needle in ("COMPONENT src", "src =", "Source_simple(", "radius", "0.1,", "beam size", "dist", "AT (0", "PREVIOUS"):
        assert find_hovered_component(BLOCKS, *_at(BLOCKS, needle)) == "Source_simple", needle
    for needle in ("SPLIT", "10 COMP", "Slit", "xwidth", "WHEN", "L > 0", "ROTATED", "RELATIVE src\nEXTEND", "EXTEND", "double x", "%}"):
        assert find_hovered_component(BLOCKS, *_at(BLOCKS, needle)) == "Slit", needle


def test_find_hovered_component_ignores_whitespace_and_text_outside_blocks():
    for needle in ("DEFINE", "TRACE", "END\n"):
        assert find_hovered_component(BLOCKS, *_at(BLOCKS, needle)) is None, needle
    line, character = _at(BLOCKS, "    radius")
    assert find_hovered_component(BLOCKS, line, character) is None
    assert find_hovered_component(BLOCKS, *_at(BLOCKS, "\nSPLIT")) is None


def test_find_hovered_component_ignores_non_component_lines():
    doc = "AT (0,0,0) RELATIVE PREVIOUS\n"
    assert find_hovered_component(doc, 0, 5) is None


def test_find_hovered_component_allows_keyword_prefixes():
    for prefix in ("SPLIT ", "SPLIT 10 ", "SPLIT 2*n ", "REMOVABLE ", "CPU ", "REMOVABLE CPU SPLIT 5 "):
        doc = prefix + "COMPONENT a = Arm()\n"
        for col in (0, doc.index("Arm")):
            assert find_hovered_component(doc, 0, col) == "Arm", prefix


def test_find_hovered_component_with_head_split_over_lines():
    doc = "COMPONENT a\n  = Arm()\n"
    assert find_hovered_component(doc, 0, 0) == "Arm"
    assert find_hovered_component(doc, 1, 4) == "Arm"


def test_find_hovered_component_skips_an_unfinished_head():
    doc = "COMPONENT a = Arm()\nAT (0,0,0) ABSOLUTE\nCOMPONENT b = \n"
    assert find_hovered_component(doc, 2, 0) is None


def test_find_hovered_component_returns_none_for_out_of_range_line():
    doc = "COMPONENT src = Arm()\n"
    assert find_hovered_component(doc, 5, 0) is None


def test_build_component_hover_markdown_includes_null_defaults():
    # Source_Maxwell_3 has several parameters whose JSON default is
    # explicitly `null` (not merely absent) -- these should still get a
    # "default: null" line, mirroring the TS `def !== undefined` check.
    spec = get_components()["Source_Maxwell_3"]
    hover = build_component_hover_markdown(spec)
    text = hover.contents.value
    assert "## Source\\_Maxwell\\_3" in text
    assert "*Category:* sources" in text
    assert "`Lmin`" in text
    assert "default: null" in text
    assert "default: 300.0" in text  # T2's default


def test_build_component_hover_markdown_handles_component_with_no_parameters():
    spec = get_components()["Arm"]
    hover = build_component_hover_markdown(spec)
    text = hover.contents.value
    assert "## Arm" in text
    assert "**Parameters**" in text


def test_hover_shows_unavailable_message_for_component_without_data(monkeypatch):
    monkeypatch.setattr("mcstas_ls.hover.get_components", lambda: {"Rotator": "Component information is unavailable"})
    doc = TextDocument("file:///a.instr", "COMPONENT r = Rotator()\n")
    ls = SimpleNamespace(workspace=SimpleNamespace(get_text_document=lambda uri: doc))
    params = lsp.HoverParams(
        text_document=lsp.TextDocumentIdentifier(uri="file:///a.instr"),
        position=lsp.Position(line=0, character=16),
    )
    text = hover(ls, params).contents.value
    assert text == "## Rotator\n\nComponent information is unavailable"


def test_find_hovered_component_is_linear_on_a_line_without_equals():
    # Exponential regex backtracking would take hours on a 40-char name with no "="
    doc = "COMPONENT " + "a" * 40
    start = time.perf_counter()
    assert find_hovered_component(doc, 0, 12) is None
    assert time.perf_counter() - start < 1


def test_find_hovered_component_with_empty_instance_name():
    doc = "COMPONENT  = Arm(\n"
    assert find_hovered_component(doc, 0, doc.index("Arm")) == "Arm"


def test_find_hovered_component_uses_lsp_lines_and_client_units():
    # Form feed is not an LSP line break; CR alone is
    doc = "x\x0cy\rCOMPONENT a = Arm()"
    assert find_hovered_component(doc, 1, doc.index("Arm") - doc.index("C")) == "Arm"
    # U+1D44E is one character but 2 UTF-16 units: UTF-16 unit 20 is the space at code point 19
    doc = "COMPONENT a\U0001D44E = Arm( )"
    utf16 = lambda ch: 2 if ord(ch) > 0xFFFF else 1
    assert find_hovered_component(doc, 0, 20, utf16) is None
    assert find_hovered_component(doc, 0, 20) == "Arm"


def test_hover_lists_parameters_whose_units_and_comments_are_missing_from_the_data():
    spec = get_components()["Filter_gen"]
    text = build_component_hover_markdown(spec).contents.value
    assert all("`" + name.replace("_", "\\_") + "`" in text for name in spec["parameter_names"])
