import json

from mcstas_ls import data


def test_get_components_fills_missing_parameter_fields_and_flags_broken_entries(monkeypatch, tmp_path):
    raw = {
        "Partial": {
            "name": "Partial",
            "category": "misc",
            "parameter_names": ["a", "b"],
            "parameter_types": {"a": "double"},
            "parameter_units": {},
        },
        "Unreadable": "Component information is unavailable",
        "NoNames": {"name": "NoNames", "category": "misc"},
    }
    monkeypatch.setattr(data, "_components", None)
    monkeypatch.setattr(data.resources, "files", lambda pkg: tmp_path)
    (tmp_path / "data").mkdir()
    (tmp_path / "data/mcstas-comps.json").write_text(json.dumps(raw))

    comps = data.get_components()
    assert comps["Partial"]["parameter_types"] == {"a": "double", "b": "unknown"}
    assert comps["Partial"]["parameter_units"] == {"a": "", "b": ""}
    assert comps["Partial"]["parameter_comments"] == {"a": "", "b": ""}
    assert comps["Partial"]["parameter_defaults"] == {}
    assert comps["Unreadable"] == data.UNAVAILABLE
    assert comps["NoNames"] == data.UNAVAILABLE
