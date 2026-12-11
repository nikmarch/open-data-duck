from __future__ import annotations

from pathlib import Path

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")


EXPECTED_COLUMNS = ["geocode", "query_name", "sign", "sex", "hhage", "hisp", "race"]


def test_census_dhc_nmf_validation_projects_declared_contract_columns() -> None:
    registry = load_registry(REGISTRY_PATH)
    source = next(source for source in registry["sources"] if source["id"] == "census.dhc-nmf")
    table = source["tables"][0]
    validation = table["validations"][0]

    assert table["id"] == "dhch_block_constraint"
    assert table["ref"] == "odd.census_dhc_nmf.x2020.dhch_block_constraint"
    assert list(table["columns_hint"]) == EXPECTED_COLUMNS
    assert validation["order_by"] == EXPECTED_COLUMNS
    assert validation["limit"] == 50

    for sql_field in ("direct_sql", "odd_sql"):
        validation_sql = validation[sql_field]
        for column in EXPECTED_COLUMNS:
            assert column in validation_sql
        assert "row_count" not in validation_sql
        assert "first_geocode" not in validation_sql
        assert "query_names" not in validation_sql
