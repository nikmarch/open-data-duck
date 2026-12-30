from __future__ import annotations

import json
import re
from pathlib import Path

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "cso.rents-planning"
CUBE_URL = "https://ws.cso.ie/public/api.restful/PxStat.Data.Cube_API.ReadDataset/{cube}/CSV/1.0/en"
TABLES = {
    "rents_annual": {
        "cube": "RIA02",
        "columns": {
            "STATISTIC": "VARCHAR",
            "Statistic Label": "VARCHAR",
            "TLIST(A1)": "BIGINT",
            "Year": "BIGINT",
            "C02970V03592": "VARCHAR",
            "Number of Bedrooms": "VARCHAR",
            "C02969V03591": "VARCHAR",
            "Property Type": "VARCHAR",
            "C03004V03625": "VARCHAR",
            "Location": "VARCHAR",
            "UNIT": "VARCHAR",
            "VALUE": "DOUBLE",
        },
        "order_by": ["Location", "Year"],
    },
    "planning_permissions_quarterly": {
        "cube": "BHQ16",
        "columns": {
            "STATISTIC": "VARCHAR",
            "Statistic Label": "VARCHAR",
            "TLIST(Q1)": "BIGINT",
            "Quarter": "VARCHAR",
            "C03788V04538": "VARCHAR",
            "NUTS 3 Region": "VARCHAR",
            "C01912V02351": "VARCHAR",
            "Type of Dwelling": "VARCHAR",
            "UNIT": "VARCHAR",
            "VALUE": "DOUBLE",
        },
        "order_by": ["TLIST(Q1)", "NUTS 3 Region", "Type of Dwelling"],
    },
}


def _load_source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def test_cso_rents_planning_declares_cc_by_csv_facades() -> None:
    source = _load_source()

    assert source["status"] == "candidate"
    assert source["categories"] == ["property-housing"]
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["license_url"] == "https://www.cso.ie/en/aboutus/whoweare/copyrightpolicy/"
    assert "Residential Tenancies Board" in source["attribution"]
    assert "Central Statistics Office Ireland" in source["attribution"]
    assert "CC BY 4.0" in source["attribution"]
    assert source["discovery"]["namespace"] == "odd.cso_rents_planning.latest"
    assert [table["id"] for table in source["tables"]] == list(TABLES)


def test_cso_rents_planning_discover_sql_pins_every_column_type() -> None:
    blocks = _load_source()["discovery"]["discover_sql"].split("UNION ALL")
    assert len(blocks) == len(TABLES)
    for block, (table_id, expected) in zip(blocks, TABLES.items()):
        assert f"'{table_id}' AS name" in block
        assert f"'{CUBE_URL.format(cube=expected['cube'])}' AS path" in block
        options = re.search(r"'(\{.*\})' AS reader_options", block)
        assert options
        assert json.loads(options.group(1)) == {"header": True, "columns": expected["columns"]}


def test_cso_rents_planning_tables_have_matching_validation_pairs() -> None:
    for table in _load_source()["tables"]:
        expected = TABLES[table["id"]]
        assert table["ref"] == f"odd.cso_rents_planning.latest.{table['id']}"
        assert set(table["columns_hint"]) == set(expected["columns"])

        (validation,) = table["validations"]
        assert validation["id"] == table["ref"]
        assert validation["source_release_floats"] is True
        assert validation["compare"] == "exact"
        assert validation["order_by"] == expected["order_by"]
        direct_sql, odd_sql = validation["direct_sql"], validation["odd_sql"]
        assert f"read_csv_auto('{CUBE_URL.format(cube=expected['cube'])}', header = true" in direct_sql
        assert f"FROM {table['ref']}" in odd_sql
        assert direct_sql.split("WHERE", 1)[1] == odd_sql.split("WHERE", 1)[1]


def test_cso_rents_planning_warns_about_overlaps_and_mixed_statistics() -> None:
    tables = {table["id"]: " ".join(table["warnings"]) for table in _load_source()["tables"]}
    assert "bedroom groups overlap" in tables["rents_annual"]
    assert "not zero" in tables["rents_annual"]
    assert "filter STATISTIC" in tables["planning_permissions_quarterly"]
    assert "Total homes = All houses + Apartments" in tables["planning_permissions_quarterly"]


def test_cso_rents_planning_control_query_types_value_from_the_whole_file() -> None:
    # Counts come first in BHQ16 and floor areas with decimals later, so a sampled read guesses BIGINT.
    planning = _load_source()["tables"][1]
    assert "sample_size = -1" in planning["validations"][0]["direct_sql"]
