from __future__ import annotations

import re
from pathlib import Path

import duckdb

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "cerf.allocations"
NAMESPACE = "odd.cerf.latest"
REF = f"{NAMESPACE}.allocations"
CSV_URL = (
    "https://data.humdata.org/dataset/29d1cc01-cc72-4249-ab15-a01b6d10bfe9/resource/"
    "d984b2ac-9a5d-4571-a7da-937f27283600/download/cerf-allocations.csv"
)
BLOCKED_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
    "getvariable", "current_setting", "duckdb_settings", "duckdb_secrets",
}
UPSTREAM_COLUMNS = (
    "tableName, projectID, agencyName, continentName, countryCode, countryName, dateUSGSignature,"
    " emergencyTypeName, projectCode, projectTitle, regionName, totalAmountApproved, windowFullName,"
    " year, projectsectors, projectclusters, projectgroupings, projectcapcodes"
)


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _discovery_row() -> tuple:
    discover_sql = _source()["discovery"]["discover_sql"]
    (row,) = duckdb.connect().execute(discover_sql.rstrip().rstrip(";")).fetchall()
    return row


def _tokens(sql: str) -> set[str]:
    return set(re.findall(r"[A-Za-z0-9_]+", sql.lower()))


def test_cerf_allocations_is_a_keyless_attribution_licensed_hdx_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "ckan"
    assert source["authority"].startswith("UN OCHA Central Emergency Response Fund (CERF)")
    assert source["license_url"] == "https://creativecommons.org/licenses/by/3.0/igo/legalcode"
    assert "CC BY-IGO 3.0" in source["attribution"]
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert "auth" not in source
    assert source["release"]["latest"]["url"] == CSV_URL
    assert source["discovery"]["namespace"] == NAMESPACE
    assert [table["id"] for table in source["tables"]] == ["allocations"]


def test_cerf_allocations_discovery_is_safe_source_controlled_sql() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]
    assert not _tokens(discover_sql) & BLOCKED_TOKENS
    assert discover_sql.count(";") == 1

    name, reader, path = _discovery_row()
    assert (name, reader) == ("allocations", "sql")
    assert ";" not in path
    assert not _tokens(path) & BLOCKED_TOKENS
    # Stable HDX resource URL only, never the short-lived signed S3 redirect target.
    assert f"FROM read_csv('{CSV_URL}', header = true, all_varchar = true)" in path
    assert "amazonaws" not in path
    for column in UPSTREAM_COLUMNS.split(", "):
        assert column in path


def test_cerf_allocations_facade_casts_typed_columns() -> None:
    path = _discovery_row()[2]
    sample = (
        "(VALUES ('M', '1', 'Food and Agriculture Organization', 'Africa', 'DJI', 'Djibouti', '2006-04-07',"
        " 'Drought', '06-FAO-010-A', 'Immediate support to pastoral communities', 'Eastern Africa', '200000.0',"
        " 'Rapid Response', '2006', 'Agriculture', 'Agriculture', NULL, NULL),"
        " ('P', '1', 'World Food Programme', 'Africa', 'SDN', 'Sudan', '2024-03-11', 'Violence/Clashes',"
        " '24-RR-WFP-008', 'Food assistance', 'Northern Africa', '7499999.0', 'Rapid Response', '2024',"
        " 'Food Security, Water, Sanitation and Hygiene', NULL, NULL, NULL))"
        f" AS t({UPSTREAM_COLUMNS})"
    )
    local_sql = path[: path.index("FROM read_csv(")] + "FROM " + sample
    con = duckdb.connect()
    rows = con.execute(
        "SELECT projectCode, projectID, dateUSGSignature::VARCHAR, year, totalAmountApproved, projectsectors"
        f" FROM ({local_sql}) ORDER BY dateUSGSignature"
    ).fetchall()
    assert rows == [
        ("06-FAO-010-A", 1, "2006-04-07", 2006, 200000.0, "Agriculture"),
        # projectID repeats across the M and P systems; projectCode is the key.
        ("24-RR-WFP-008", 1, "2024-03-11", 2024, 7499999.0, "Food Security, Water, Sanitation and Hygiene"),
    ]
    types = {row[0]: row[1] for row in con.execute(f"DESCRIBE ({local_sql})").fetchall()}
    assert types["projectID"] == "BIGINT"
    assert types["dateUSGSignature"] == "DATE"
    assert types["totalAmountApproved"] == "DOUBLE"
    assert types["year"] == "INTEGER"


def test_cerf_allocations_table_has_matching_validation_pair() -> None:
    (table,) = _source()["tables"]
    assert table["ref"] == REF
    assert table["rows_basis"] == "full"
    for column in UPSTREAM_COLUMNS.split(", "):
        assert column in table["columns_hint"]

    (validation,) = table["validations"]
    assert validation["id"] == REF
    assert validation["release"] == "latest"
    assert validation["source_release_floats"] is True
    assert validation["compare"] == "exact"
    assert validation["order_by"] == ["dateUSGSignature", "projectCode"]
    assert validation["limit"] == 5

    direct_sql = validation["direct_sql"]
    odd_sql = validation["odd_sql"]
    assert f"read_csv('{CSV_URL}', all_varchar = true)" in direct_sql
    assert f"FROM {REF}\n" in odd_sql
    assert "read_csv" not in odd_sql
    tail = lambda sql: sql[sql.index("ORDER BY") :]
    assert tail(direct_sql) == tail(odd_sql)


def test_cerf_allocations_warnings_cover_data_quality_quirks() -> None:
    warnings = "\n".join(_source()["tables"][0]["warnings"])
    assert "projectID repeats" in warnings
    assert "Do not split on commas" in warnings
    assert "not disbursements" in warnings
    assert "in place every week" in warnings
    assert "hdx_hapi.funding" in warnings
