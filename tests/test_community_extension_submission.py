from __future__ import annotations

import re
from pathlib import Path

import yaml


DESCRIPTOR = Path("docs/community-extensions/open_data_duck/description.yml")
README = Path("docs/community-extensions/open_data_duck/README.md")
PYPROJECT = Path("pyproject.toml")

FULL_SHA = re.compile(r"^[0-9a-f]{40}$")
ALLOWED_HELLO_WORLD_SURFACES = {
    "open_data_duck_ping",
    "open_data_sources",
}


def load_descriptor() -> dict:
    return yaml.safe_load(DESCRIPTOR.read_text(encoding="utf-8"))


def project_version() -> str:
    pyproject = PYPROJECT.read_text(encoding="utf-8")
    match = re.search(r'^version = "([^"]+)"$', pyproject, re.M)
    assert match is not None
    return match.group(1)


def test_community_extension_descriptor_has_required_submission_fields() -> None:
    descriptor = load_descriptor()

    assert descriptor["extension"]["name"] == "open_data_duck"
    assert descriptor["extension"]["description"]
    assert descriptor["extension"]["version"] == project_version()
    assert descriptor["extension"]["language"] == "C++"
    assert descriptor["extension"]["build"] == "cmake"
    assert descriptor["extension"]["license"] == "MIT"
    assert descriptor["extension"]["maintainers"] == ["nikmarch"]
    assert descriptor["extension"]["use_merged_vcpkg_manifest"] is True
    assert descriptor["repo"]["github"] == "nikmarch/open-data-duck"
    assert FULL_SHA.match(descriptor["repo"]["ref"])
    assert descriptor["docs"]["hello_world"].strip()
    assert descriptor["docs"]["extended_description"].strip()


def test_community_extension_descriptor_documents_current_platform_scope() -> None:
    descriptor = load_descriptor()
    excluded = set(descriptor["extension"]["excluded_platforms"].split(";"))

    assert "linux_amd64" not in excluded
    assert "osx_arm64" not in excluded
    assert "windows_amd64" not in excluded
    assert {
        "linux_arm64",
        "linux_amd64_musl",
        "linux_arm64_musl",
        "osx_amd64",
        "windows_arm64",
        "windows_amd64_mingw",
        "wasm_mvp",
        "wasm_eh",
        "wasm_threads",
    }.issubset(excluded)


def test_community_extension_hello_world_uses_real_current_surfaces() -> None:
    hello_world = load_descriptor()["docs"]["hello_world"]

    assert "INSTALL open_data_duck FROM community;" in hello_world
    assert "LOAD open_data_duck;" in hello_world
    assert "ATTACH ':memory:' AS odd (TYPE open_data_duck);" in hello_world
    assert "FROM odd.index" in hello_world
    assert "open_data_table" not in hello_world
    assert "open_data_read" not in hello_world

    called_functions = set(re.findall(r"\b(open_data_[a-z0-9_]+)\s*\(", hello_world))
    assert called_functions <= ALLOWED_HELLO_WORLD_SURFACES


def test_community_extension_submission_readme_points_at_upstream_target() -> None:
    readme = README.read_text(encoding="utf-8")

    assert "duckdb/community-extensions/extensions/open_data_duck/description.yml" in readme
    assert "Refresh `repo.ref`" in readme
    assert "full commit SHA" in readme
    assert "GitHub Pages custom extension repository" in readme
    assert "v2.0.1" in readme
    assert "v2.0.0" in readme
    assert "FORCE INSTALL open_data_duck FROM 'https://nikmarch.github.io/open-data-duck/extensions';" in readme
