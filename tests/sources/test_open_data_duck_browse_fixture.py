from __future__ import annotations

from pathlib import Path

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")


def test_browse_fixture_contract_validation_is_self_contained() -> None:
    registry = load_registry(REGISTRY_PATH)
    source = next(
        source for source in registry["sources"] if source["id"] == "aaa.open-data-duck-browse-fixture"
    )
    table = source["tables"][0]
    validation = table["validations"][0]

    assert source["status"] == "candidate"
    assert source["discovery"]["namespace"] == "odd.browse_fixture.latest"
    assert table["id"] == "public_numbers"
    assert table["ref"] == "odd.browse_fixture.latest.public_numbers"
    assert table["columns_hint"] == {"n": "Fixture number used by the browseability smoke table."}
    assert validation["id"] == table["ref"]
    assert "LOAD open_data_duck;" in validation["odd_sql"]
    assert "ATTACH ':memory:' AS odd (TYPE open_data_duck);" in validation["odd_sql"]
    assert "FROM odd.browse_fixture.latest.public_numbers" in validation["odd_sql"]
