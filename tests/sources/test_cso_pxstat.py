from __future__ import annotations

import json
import re
from pathlib import Path

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
CUBE_URL = "https://ws.cso.ie/public/api.restful/PxStat.Data.Cube_API.ReadDataset/{cube}/CSV/1.0/en"
TABLES = {
    "cpi": {
        "cube": "CPM02",
        "order_by": ["TLIST(M1)"],
        "columns": [
            "STATISTIC",
            "TLIST(M1)",
            "Month",
            "C02071V02502",
            "Selected Base Reference Period",
            "UNIT",
            "VALUE",
        ],
    },
    "population_estimates": {
        "cube": "PEA01",
        "order_by": ["TLIST(A1)"],
        "columns": ["TLIST(A1)", "Age Group", "Sex", "UNIT", "VALUE"],
    },
}
NATIVE_BLOCKED_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
}


def _load_source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == "cso.pxstat")


def test_cso_pxstat_declares_cc_by_csv_facades() -> None:
    source = _load_source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["license_url"] == "https://www.cso.ie/en/aboutus/whoweare/copyrightpolicy/"
    assert "Central Statistics Office Ireland" in source["attribution"]
    assert "CC BY 4.0" in source["attribution"]
    assert source["discovery"]["namespace"] == "odd.cso_pxstat.latest"
    assert source["release"]["latest"]["url"] == CUBE_URL.format(cube="CPM02")
    assert [table["id"] for table in source["tables"]] == list(TABLES)


def test_cso_pxstat_tables_have_matching_validation_pairs() -> None:
    source = _load_source()
    discover_sql = source["discovery"]["discover_sql"]
    for table in source["tables"]:
        expected = TABLES[table["id"]]
        url = CUBE_URL.format(cube=expected["cube"])
        assert table["ref"] == f"odd.cso_pxstat.latest.{table['id']}"
        assert f"'{table['id']}' AS name" in discover_sql
        assert f"'{url}' AS path" in discover_sql
        assert table["ask_for"]
        assert any("Smoke sample on 2026-12-13" in warning for warning in table["warnings"])
        for column in expected["columns"]:
            assert column in table["columns_hint"]

        (validation,) = table["validations"]
        assert validation["id"] == table["ref"]
        assert validation["release"] == "latest"
        assert validation["compare"] == "exact"
        assert validation["order_by"] == expected["order_by"]
        assert validation["limit"] == 5
        assert f"read_csv_auto('{url}', header = true)" in validation["direct_sql"]
        assert f"FROM {table['ref']}" in validation["odd_sql"]
        assert "read_csv" not in validation["odd_sql"]
        select_list = ", ".join(f'"{column}"' for column in expected["columns"])
        for sql in (validation["direct_sql"], validation["odd_sql"]):
            assert f"SELECT {select_list}" in sql
            assert f'ORDER BY "{expected["order_by"][0]}"' in sql
        direct_where = validation["direct_sql"].split("WHERE", 1)[1]
        odd_where = validation["odd_sql"].split("WHERE", 1)[1]
        assert direct_where == odd_where


def test_cso_pxstat_population_warns_about_overlapping_age_groups() -> None:
    source = _load_source()
    table = next(table for table in source["tables"] if table["id"] == "population_estimates")
    assert any("Age groups overlap" in warning for warning in table["warnings"])
    assert any("thousands" in warning for warning in table["warnings"])


def test_cso_pxstat_discover_sql_passes_native_source_sql_guard() -> None:
    discover_sql = _load_source()["discovery"]["discover_sql"]
    assert ";" not in discover_sql
    tokens = set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower()))
    assert not tokens & NATIVE_BLOCKED_TOKENS
    assert discover_sql.count("'{\"header\":true}' AS reader_options") == 2
    assert json.loads('{"header":true}') == {"header": True}
