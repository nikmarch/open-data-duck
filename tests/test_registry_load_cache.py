from __future__ import annotations

from pathlib import Path

import yaml

from odd.registry_model import load_registry, load_yaml


def _write_registry(root: Path, sources: list[dict]) -> Path:
    sources_dir = root / "sources"
    sources_dir.mkdir(exist_ok=True)
    for source in sources:
        (sources_dir / f"{source['id']}.yml").write_text(yaml.safe_dump(source), encoding="utf-8")
    registry_path = root / "sources.yml"
    registry_path.write_text("sources_dir: sources\n", encoding="utf-8")
    return registry_path


def test_repeated_loads_return_independent_copies(tmp_path: Path) -> None:
    registry_path = _write_registry(tmp_path, [{"id": "a.one", "tables": [{"id": "t"}]}])

    first = load_registry(registry_path)
    first["sources"][0]["tables"][0]["id"] = "mutated"
    first["sources"][0]["status"] = "mutated"

    second = load_registry(registry_path)
    assert second["sources"][0]["tables"][0]["id"] == "t"
    assert "status" not in second["sources"][0]
    assert second == load_registry(registry_path)


def test_changed_source_file_is_reloaded(tmp_path: Path) -> None:
    registry_path = _write_registry(tmp_path, [{"id": "a.one", "status": "candidate"}])
    assert load_registry(registry_path)["sources"][0]["status"] == "candidate"

    source_file = tmp_path / "sources" / "a.one.yml"
    source_file.write_text(yaml.safe_dump({"id": "a.one", "status": "stable"}), encoding="utf-8")
    assert load_registry(registry_path)["sources"][0]["status"] == "stable"

    source_file.unlink()
    (tmp_path / "sources" / "b.two.yml").write_text(yaml.safe_dump({"id": "b.two"}), encoding="utf-8")
    assert [s["id"] for s in load_registry(registry_path)["sources"]] == ["b.two"]


def test_load_yaml_uses_libyaml_parser_when_available(tmp_path: Path) -> None:
    path = tmp_path / "x.yml"
    path.write_text("id: x\nn: 1\nlist:\n  - a\n  - 2\n", encoding="utf-8")
    assert load_yaml(path) == {"id": "x", "n": 1, "list": ["a", 2]}
    if yaml.__with_libyaml__:
        from odd import registry_model

        assert registry_model._YAML_LOADER is yaml.CSafeLoader
