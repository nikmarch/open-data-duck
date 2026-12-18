from __future__ import annotations

import re
from pathlib import Path

import duckdb
import pytest

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
NAMESPACE = "odd.un_peacekeeping.latest"
HDX = "https://data.humdata.org/dataset/"
FATALITIES_URL = (
    HDX + "4ce16b45-5526-471d-8918-2ed76082f1c8/resource/"
    "4cfc43b6-cc9c-403b-966f-fc37b8dd7d4b/download/dppadposs-fatalities.csv"
)
PERSONNEL_URL = (
    HDX + "76d1790e-1303-4284-a245-e9093419e357/resource/"
    "ee990c5a-f9c0-418c-bc1c-de4d90b60544/download/dpo-uchistorical.csv"
)
SOURCES = {
    "un_peacekeeping.fatalities": ("fatalities", FATALITIES_URL, ["incident_date", "casualty_id"]),
    "un_peacekeeping.uniformed_personnel": (
        "uniformed_personnel",
        PERSONNEL_URL,
        ["mission_acronym", "personnel_type"],
    ),
}
BLOCKED_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
    "getvariable", "current_setting", "duckdb_settings", "duckdb_secrets",
}


def _source(source_id: str) -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == source_id)


def _discovery_row(source_id: str) -> tuple:
    discover_sql = _source(source_id)["discovery"]["discover_sql"]
    (row,) = duckdb.connect().execute(discover_sql.rstrip().rstrip(";")).fetchall()
    return row


def _tokens(sql: str) -> set[str]:
    return set(re.findall(r"[A-Za-z0-9_]+", sql.lower()))


def _local(source_id: str, sample: str) -> str:
    path = _discovery_row(source_id)[2]
    return path[: path.index("FROM read_csv(")] + "FROM " + sample


@pytest.mark.parametrize("source_id", sorted(SOURCES))
def test_un_peacekeeping_is_a_keyless_cc_by_igo_hdx_source(source_id: str) -> None:
    source = _source(source_id)
    table_id, url, _ = SOURCES[source_id]

    assert source["status"] == "candidate"
    assert source["source_type"] == "ckan"
    assert source["authority"].startswith("United Nations Peace and Security Pillar (DPPA / DPO)")
    assert source["license_url"] == "https://creativecommons.org/licenses/by/3.0/igo/legalcode"
    assert "CC BY-IGO 3.0" in source["attribution"]
    assert "https://psdata.un.org" in source["attribution"]
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert "auth" not in source
    assert source["release"]["latest"]["url"] == url
    assert source["discovery"]["namespace"] == NAMESPACE
    assert [table["id"] for table in source["tables"]] == [table_id]


@pytest.mark.parametrize("source_id", sorted(SOURCES))
def test_un_peacekeeping_discovery_is_safe_source_controlled_sql(source_id: str) -> None:
    table_id, url, _ = SOURCES[source_id]
    discover_sql = _source(source_id)["discovery"]["discover_sql"]
    assert not _tokens(discover_sql) & BLOCKED_TOKENS
    assert discover_sql.count(";") == 1

    name, reader, path = _discovery_row(source_id)
    assert (name, reader) == (table_id, "sql")
    assert ";" not in path
    assert not _tokens(path) & BLOCKED_TOKENS
    # Stable HDX resource URL only, never the short-lived signed S3 redirect target.
    assert f"FROM read_csv('{url}', header = true, all_varchar = true)" in path
    assert "amazonaws" not in path


def test_un_peacekeeping_fatalities_facade_pins_types() -> None:
    sample = (
        "(VALUES ('1', '1948-07-06', 'UNTSO-1948-07-02408', 'UNTSO', 'Fatality', 'M', 'France', 'Military',"
        " 'Malicious Act', '250.0', 'FRA', '2026-12-16'),"
        " ('2', '2024-07-30', 'UNIFIL-2024-07-00004', 'UNIFIL', 'Fatality', NULL, 'ZZ [Undetermined]',"
        " 'Local', 'Unknown', NULL, NULL, '2026-12-16'))"
        " AS t(id, incident_date, casualty_id, mission_acronym, type_of_casualty, gender, casualty_nationality,"
        " casualty_personnel_type, type_of_incident, m49_code, isocode3, last_update)"
    )
    con = duckdb.connect()
    local_sql = _local("un_peacekeeping.fatalities", sample)
    types = {row[0]: row[1] for row in con.execute(f"DESCRIBE {local_sql}").fetchall()}
    assert types["id"] == "BIGINT"
    assert types["incident_date"] == "DATE"
    assert types["m49_code"] == "INTEGER"
    assert types["last_update"] == "DATE"

    rows = con.execute(
        f"SELECT casualty_id, incident_date::VARCHAR, m49_code, isocode3 FROM ({local_sql}) ORDER BY id"
    ).fetchall()
    assert rows == [
        ("UNTSO-1948-07-02408", "1948-07-06", 250, "FRA"),
        ("UNIFIL-2024-07-00004", "2024-07-30", None, None),
    ]


def test_un_peacekeeping_uniformed_personnel_facade_casts_counts() -> None:
    sample = (
        "(VALUES ('1', '434122', 'India', '356', 'IND', 'UNMIS', 'Troops', '2597.0', '6.0', '2010-01-31'),"
        " ('2', '434123', 'Nepal', '524', 'NPL', 'MINUSCA', 'Individual Police', NULL, '3.0', '2026-09-30'))"
        " AS t(id, contribution_id, contributing_country, m49_code, isocode3, mission_acronym, personnel_type,"
        " male_personnel, female_personnel, last_reporting_date)"
    )
    local_sql = _local("un_peacekeeping.uniformed_personnel", sample)
    rows = duckdb.connect().execute(
        "SELECT contribution_id, m49_code, male_personnel, female_personnel, last_reporting_date::VARCHAR,"
        " typeof(male_personnel)"
        f" FROM ({local_sql}) ORDER BY id"
    ).fetchall()
    assert rows == [
        (434122, 356, 2597, 6, "2010-01-31", "INTEGER"),
        (434123, 524, None, 3, "2026-09-30", "INTEGER"),
    ]


@pytest.mark.parametrize("source_id", sorted(SOURCES))
def test_un_peacekeeping_table_has_matching_validation_pair(source_id: str) -> None:
    table_id, url, order_by = SOURCES[source_id]
    (table,) = _source(source_id)["tables"]
    ref = f"{NAMESPACE}.{table_id}"
    assert table["ref"] == ref
    assert table["rows_basis"] == "full"

    (validation,) = table["validations"]
    assert validation["id"] == ref
    assert validation["release"] == "latest"
    assert validation["source_release_floats"] is True
    assert validation["compare"] == "exact"
    assert validation["order_by"] == order_by
    assert validation["limit"] == 5

    direct_sql = validation["direct_sql"]
    odd_sql = validation["odd_sql"]
    assert f"read_csv('{url}', header = true)" in direct_sql
    assert f"FROM {ref}\n" in odd_sql
    assert "read_csv" not in odd_sql
    tail = lambda sql: sql[sql.index("WHERE") :]
    assert tail(direct_sql) == tail(odd_sql)


def test_un_peacekeeping_warnings_cover_data_quality_quirks() -> None:
    fatalities = "\n".join(_source("un_peacekeeping.fatalities")["tables"][0]["warnings"])
    assert "before 2000 may be incomplete" in fatalities
    assert "isocode3 is NULL on 51 rows" in fatalities
    assert "To Be Determined" in fatalities
    assert "ucdp.ged" in fatalities

    personnel = "\n".join(_source("un_peacekeeping.uniformed_personnel")["tables"][0]["warnings"])
    assert "Always filter one last_reporting_date" in personnel
    assert "coalesce" in personnel
    assert "Pre-2010" in personnel
