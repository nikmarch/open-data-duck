from __future__ import annotations

import re
from pathlib import Path

import duckdb

from odd.registry import load_registry
from odd.source_coverage import classify_source, load_plan, source_categories


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "awsd.incidents"
NAMESPACE = "odd.awsd.latest"
REF = f"{NAMESPACE}.incidents"
CSV_URL = (
    "https://data.humdata.org/dataset/21dff2f8-dbeb-4391-9133-d521844e19a1/resource/"
    "078496f9-d964-43c2-8116-4c04a1044502/download/global-security-incidents"
)
BLOCKED_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
    "getvariable", "current_setting", "duckdb_settings", "duckdb_secrets",
}
# The 44 upstream headers, in file order, as published on HDX (spaces and all).
UPSTREAM_COLUMNS = [
    "Incident ID", "Year", "Month", "Day", "Country Code", "Country", "Region", "District", "City",
    "UN", "INGO", "ICRC", "NRCS and IFRC", "NNGO", "Other",
    "Nationals killed", "Nationals wounded", "Nationals kidnapped", "Nationals detained", "Total nationals",
    "Internationals killed", "Internationals wounded", "Internationals kidnapped", "Internationals detained",
    "Total internationals", "Total killed", "Total wounded", "Total kidnapped", "Total detained", "Total affected",
    "Gender Male", "Gender Female", "Gender Unknown", "Means of attack", "Attack context", "Location",
    "Latitude", "Longitude", "Motive", "Actor type", "Actor name", "Details", "Verified", "Source",
]
FACADE_COLUMNS = [
    "incident_id", "year", "month", "day", "country_code", "country", "region", "district", "city",
    "un", "ingo", "icrc", "nrcs_and_ifrc", "nngo", "other",
    "nationals_killed", "nationals_wounded", "nationals_kidnapped", "nationals_detained", "total_nationals",
    "internationals_killed", "internationals_wounded", "internationals_kidnapped", "internationals_detained",
    "total_internationals", "total_killed", "total_wounded", "total_kidnapped", "total_detained", "total_affected",
    "gender_male", "gender_female", "gender_unknown", "means_of_attack", "attack_context", "location",
    "latitude", "longitude", "motive", "actor_type", "actor_name", "details", "verified", "source",
]


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _discovery_row() -> tuple:
    discover_sql = _source()["discovery"]["discover_sql"]
    (row,) = duckdb.connect().execute(discover_sql.rstrip().rstrip(";")).fetchall()
    return row


def _tokens(sql: str) -> set[str]:
    return set(re.findall(r"[A-Za-z0-9_]+", sql.lower()))


def test_awsd_is_a_keyless_cc_by_hdx_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "ckan"
    assert source["authority"].startswith("Humanitarian Outcomes, Aid Worker Security Database (AWSD)")
    assert "Humanitarian Data Exchange (HDX)" in source["authority"]
    assert source["license_url"] == "https://creativecommons.org/licenses/by/4.0/"
    assert "https://aidworkersecurity.org" in source["attribution"]
    assert "https://data.humdata.org/dataset/aid-worker-security-data-global" in source["attribution"]
    assert "CC BY 4.0" in source["attribution"]
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert "auth" not in source
    assert source["release"]["latest"] == {"method": "static-url", "url": CSV_URL}
    assert source["discovery"]["namespace"] == NAMESPACE
    assert [table["id"] for table in source["tables"]] == ["incidents"]


def test_awsd_is_classified_as_global_conflict_humanitarian() -> None:
    plan = load_plan(Path("docs/source-coverage.yml"))
    assert classify_source(SOURCE_ID, source_categories(SOURCE_ID), plan.classify) == ("conflict-humanitarian", "global")


def test_awsd_discovery_is_safe_source_controlled_sql() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]
    assert not _tokens(discover_sql) & BLOCKED_TOKENS
    assert discover_sql.count(";") == 1

    name, reader, path = _discovery_row()
    assert (name, reader) == ("incidents", "sql")
    assert ";" not in path
    assert not _tokens(path) & BLOCKED_TOKENS
    # Stable HDX resource URL only, never the short-lived signed S3 redirect target.
    assert f"FROM read_csv('{CSV_URL}', header = true, all_varchar = true)" in path
    assert "amazonaws" not in path
    # Every upstream header is read and renamed to snake_case; nothing is dropped.
    for upstream, facade in zip(UPSTREAM_COLUMNS, FACADE_COLUMNS):
        assert f'"{upstream}"' in path, upstream
        assert f" AS {facade}" in path or f" AS {facade}," in path, facade
    assert 'trim("Source") AS source' in path


def test_awsd_facade_snake_cases_and_casts_the_hdx_columns() -> None:
    path = _discovery_row()[2]
    quoted = ", ".join(f'"{column}"' for column in UPSTREAM_COLUMNS)
    sample = (
        "(VALUES ('4582', '2025', '4', '11', 'SD', 'Sudan', 'North Darfur', 'Al Fasher', 'Zamzam Refugee Camp',"
        " '0', '11', '0', '0', '0', '0', '11', '0', '0', '0', '11', '0', '0', '0', '0', '0', '11', '0', '0', '0', '11',"
        " '2', '0', '9', 'Complex attack', 'Raid', 'Project site', '13.488522', '25.310667', 'Political',"
        " 'Non-state armed group: National', 'Rapid Support Forces (RSF)', '11 INGO health clinic national staff were killed.',"
        " 'Yes', ' Official Report'),"
        " ('35', '1997', NULL, NULL, NULL, NULL, NULL, NULL, NULL,"
        " '1', '0', '0', '0', '0', '0', '0', '0', '1', '0', '1', '0', '0', '0', '0', '0', '0', '0', '1', '0', '1',"
        " '0', '0', '1', 'Kidnapping', 'Unknown', 'Unknown', NULL, NULL, 'Unknown',"
        " 'Unknown', 'Unknown', 'One UN national staff member was kidnapped.', 'Archived', 'Archived'))"
        f" AS t({quoted})"
    )
    local_sql = path[: path.index("FROM read_csv(")] + "FROM " + sample
    con = duckdb.connect()
    columns = [row[0] for row in con.execute(f"DESCRIBE SELECT * FROM ({local_sql})").fetchall()]
    assert columns == FACADE_COLUMNS

    rows = con.execute(
        "SELECT incident_id, year, month, day, country_code, ingo, total_killed, total_affected, gender_unknown,"
        " latitude, longitude, actor_name, verified, source"
        f" FROM ({local_sql}) ORDER BY incident_id"
    ).fetchall()
    assert rows == [
        (35, 1997, None, None, None, 0, 0, 1, 1, None, None, "Unknown", "Archived", "Archived"),
        (4582, 2025, 4, 11, "SD", 11, 11, 11, 9, 13.488522, 25.310667, "Rapid Support Forces (RSF)", "Yes", "Official Report"),
    ]
    described = {row[0]: row[1] for row in con.execute(f"DESCRIBE SELECT * FROM ({local_sql})").fetchall()}
    assert described["incident_id"] == "BIGINT"
    assert described["year"] == "INTEGER"
    assert described["total_killed"] == "INTEGER"
    assert described["latitude"] == "DOUBLE"
    assert described["country_code"] == "VARCHAR"


def test_awsd_table_has_matching_validation_pair() -> None:
    (table,) = _source()["tables"]
    assert table["ref"] == REF
    assert table["rows_basis"] == "full"
    for column in ("incident_id", "country_code", "total_killed", "total_affected", "verified", "means_of_attack"):
        assert column in table["columns_hint"]

    (validation,) = table["validations"]
    assert validation["id"] == REF
    assert validation["release"] == "latest"
    assert validation["source_release_floats"] is True
    assert validation["compare"] == "exact"
    assert validation["order_by"] == ["total_killed DESC", "incident_id"]
    assert validation["limit"] == 5

    direct_sql = validation["direct_sql"]
    odd_sql = validation["odd_sql"]
    assert f"read_csv('{CSV_URL}', header = true, all_varchar = true)" in direct_sql
    assert f"FROM {REF}\n" in odd_sql
    assert "read_csv" not in odd_sql
    assert "spatial" not in odd_sql
    tail = lambda sql: sql[sql.index("ORDER BY") :]
    assert tail(direct_sql) == tail(odd_sql)


def test_awsd_warnings_cover_definition_and_provisional_rows() -> None:
    table = _source()["tables"][0]
    warnings = "\n".join(table["warnings"])
    assert "aid-worker victims only" in warnings
    assert "Pending" in warnings
    assert "alpha-2" in warnings
    assert "one incident, not one victim" in warnings
    assert "replaced in place daily" in warnings
    assert "un_peacekeeping.fatalities" in warnings
    assert any("verified" in item for item in table["ask_for"])
