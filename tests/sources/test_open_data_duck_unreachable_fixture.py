from __future__ import annotations

from pathlib import Path

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "aaa.open-data-duck-unreachable-fixture"


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def test_unreachable_fixture_release_lookup_fails_on_purpose() -> None:
    source = _source()
    latest = source["release"]["latest"]

    assert source["status"] == "candidate"
    assert latest["resolve_sql"].startswith("SELECT error(")
    assert "403" in latest["resolve_sql"]
    assert source["release"]["pinned"]["duckdb_setting"] == "odd_unreachable_fixture_release"
    assert source["release"]["pinned"]["example"] == "fixture"


def test_unreachable_fixture_sorts_before_every_real_source() -> None:
    registry = load_registry(REGISTRY_PATH)
    ids = [source["id"] for source in registry["sources"] if "discovery" in source]

    # odd.tables scans sources in registry order; the fixture must be hit before any real
    # source so a scan that died on it would surface as an empty or failing catalog.
    assert ids[0].startswith("aaa.")
    assert SOURCE_ID in ids[:5]


def test_unreachable_fixture_contract_validation_pins_the_release() -> None:
    source = _source()
    table = source["tables"][0]
    validation = table["validations"][0]

    assert source["discovery"]["namespace"] == "odd.unreachable_fixture.latest"
    assert table["ref"] == "odd.unreachable_fixture.latest.numbers"
    assert validation["id"] == table["ref"]
    assert "SET VARIABLE odd_unreachable_fixture_release = 'fixture';" in validation["odd_sql"]
    assert "FROM odd.unreachable_fixture.latest.numbers" in validation["odd_sql"]
    assert validation["direct_sql"].strip() == "SELECT 3 AS n;"
