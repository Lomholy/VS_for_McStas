"""Loader for the McStas component data bundled with the package.

Ported from the ad hoc `import * as data from './mcstas-comps.json'` plus
`ensureComponentsLoaded()` pattern used in completion.ts/hover.ts; both
modules there re-import the same JSON module, whereas here they share one
lazily loaded dict.

Each value is either a component dict or a string saying the component's
information is unavailable. Component dicts are completed on load so that
every name in `parameter_names` has an entry in the per-parameter text
fields; mcstasscript leaves some units and comments out.
"""

from __future__ import annotations

import json
from importlib import resources
from typing import Any

UNAVAILABLE = "Component information is unavailable"

_REQUIRED_KEYS = ("name", "category", "parameter_names")
_PARAMETER_TEXT_FIELDS = {"parameter_types": "unknown", "parameter_units": "", "parameter_comments": ""}

_components: dict[str, Any] | None = None


def _complete(spec: Any) -> dict[str, Any] | str:
    if isinstance(spec, str):
        return spec
    if not isinstance(spec, dict) or any(key not in spec for key in _REQUIRED_KEYS):
        return UNAVAILABLE
    spec.setdefault("parameter_defaults", {})
    for field, fallback in _PARAMETER_TEXT_FIELDS.items():
        values = spec.setdefault(field, {})
        for name in spec["parameter_names"]:
            values.setdefault(name, fallback)
    return spec


def get_components() -> dict[str, Any]:
    global _components
    if _components is None:
        data_path = resources.files("mcstas_ls").joinpath("data/mcstas-comps.json")
        with data_path.open("r", encoding="utf-8") as f:
            _components = {name: _complete(spec) for name, spec in json.load(f).items()}
    return _components
