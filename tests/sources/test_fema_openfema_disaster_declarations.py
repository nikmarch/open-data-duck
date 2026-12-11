from __future__ import annotations

from pathlib import Path

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")


def test_fema_disaster_declarations_validation_projects_contract_columns() -> None:
    registry = load_registry(REGISTRY_PATH)
    source = next(source for source in registry["sources"] if source["id"] == "fema.openfema.disaster-declarations")
    table = source["tables"][0]
    validation = table["validations"][0]

    expected_columns = set(table["columns_hint"])

    assert table["ref"] == "odd.fema.latest.disaster_declarations"
    assert validation["id"] == table["ref"]
    assert validation["description"].endswith("stable declaration rows.")
    assert validation["order_by"] == ["state", "disasterNumber"]
    assert "count(*) AS declarations" not in validation["odd_sql"]
    assert "FROM odd.fema.latest.disaster_declarations" in validation["odd_sql"]

    for column in expected_columns:
        assert column in validation["direct_sql"]
        assert column in validation["odd_sql"]
