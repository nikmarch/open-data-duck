from __future__ import annotations

from pathlib import Path

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")


def test_fema_ihp_valid_registrations_validation_projects_contract_columns() -> None:
    registry = load_registry(REGISTRY_PATH)
    source = next(source for source in registry["sources"] if source["id"] == "fema.openfema.ihp-valid-registrations")
    table = source["tables"][0]
    validation = table["validations"][0]

    expected_columns = set(table["columns_hint"])

    assert table["ref"] == "odd.fema.latest.ihp_valid_registrations"
    assert validation["id"] == table["ref"]
    assert validation["description"].endswith("stable registration rows.")
    assert validation["order_by"] == ["damagedStateAbbreviation", "disasterNumber", "damagedZipCode"]
    assert "count(*) AS registrations" not in validation["odd_sql"]
    assert "FROM odd.fema.latest.ihp_valid_registrations" in validation["odd_sql"]

    for column in expected_columns:
        assert column in validation["direct_sql"]
        assert column in validation["odd_sql"]
