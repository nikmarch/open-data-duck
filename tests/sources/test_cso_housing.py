from __future__ import annotations

import json
import re
from pathlib import Path

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "cso.housing"
CUBE_URL = "https://ws.cso.ie/public/api.restful/PxStat.Data.Cube_API.ReadDataset/{cube}/CSV/1.0/en"
TABLES = {
    "rppi": {
        "cube": "HPM09",
        "columns": {
            "STATISTIC": "VARCHAR",
            "Statistic Label": "VARCHAR",
            "TLIST(M1)": "BIGINT",
            "Month": "VARCHAR",
            "C02803V03373": "VARCHAR",
            "Type of Residential Property": "VARCHAR",
            "UNIT": "VARCHAR",
            "VALUE": "DOUBLE",
        },
        "order_by": ["TLIST(M1)", "STATISTIC"],
    },
    "new_dwelling_completions": {
        "cube": "NDQ05",
        "columns": {
            "STATISTIC": "VARCHAR",
            "STATISTIC Label": "VARCHAR",
            "TLIST(Q1)": "BIGINT",
            "Quarter": "VARCHAR",
            "C03789V04537": "VARCHAR",
            "Local Authority": "VARCHAR",
            "UNIT": "VARCHAR",
            "VALUE": "BIGINT",
        },
        "order_by": ["TLIST(Q1)", "Local Authority"],
    },
}


def _load_source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def test_cso_housing_declares_cc_by_csv_facades() -> None:
    source = _load_source()

    assert source["status"] == "candidate"
    assert source["categories"] == ["property-housing"]
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["license_url"] == "https://www.cso.ie/en/aboutus/whoweare/copyrightpolicy/"
    assert "Central Statistics Office Ireland" in source["attribution"]
    assert "CC BY 4.0" in source["attribution"]
    assert source["discovery"]["namespace"] == "odd.cso_housing.latest"
    assert [table["id"] for table in source["tables"]] == list(TABLES)


def test_cso_housing_discover_sql_pins_every_column_type() -> None:
    blocks = _load_source()["discovery"]["discover_sql"].split("UNION ALL")
    assert len(blocks) == len(TABLES)
    for block, (table_id, expected) in zip(blocks, TABLES.items()):
        assert f"'{table_id}' AS name" in block
        assert f"'{CUBE_URL.format(cube=expected['cube'])}' AS path" in block
        options = re.search(r"'(\{.*\})' AS reader_options", block)
        assert options
        assert json.loads(options.group(1)) == {"header": True, "columns": expected["columns"]}


def test_cso_housing_tables_have_matching_validation_pairs() -> None:
    for table in _load_source()["tables"]:
        expected = TABLES[table["id"]]
        assert table["ref"] == f"odd.cso_housing.latest.{table['id']}"
        assert set(table["columns_hint"]) == set(expected["columns"])

        (validation,) = table["validations"]
        assert validation["id"] == table["ref"]
        assert validation["source_release_floats"] is True
        assert validation["compare"] == "exact"
        assert validation["order_by"] == expected["order_by"]
        direct_sql, odd_sql = validation["direct_sql"], validation["odd_sql"]
        assert f"read_csv_auto('{CUBE_URL.format(cube=expected['cube'])}', header = true)" in direct_sql
        assert f"FROM {table['ref']}" in odd_sql
        assert direct_sql.split("WHERE", 1)[1] == odd_sql.split("WHERE", 1)[1]


def test_cso_housing_warns_about_mixed_statistics_and_totals() -> None:
    tables = {table["id"]: table for table in _load_source()["tables"]}
    assert any("filter STATISTIC" in warning for warning in tables["rppi"]["warnings"])
    assert any("provisional" in warning for warning in tables["rppi"]["warnings"])
    assert any("Ireland total" in warning for warning in tables["new_dwelling_completions"]["warnings"])
