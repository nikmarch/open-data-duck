from __future__ import annotations

import json
import re
from pathlib import Path

import duckdb

from odd.registry import load_registry
from odd.source_coverage import classify_source, load_plan, source_categories


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "fra.safety.accidents"
NAMESPACE = "odd.fra_safety.latest"
FORM54_COLUMNS = [
    "reportingrailroadcode",
    "reportingrailroadname",
    "accidentnumber",
    "incidentkey",
    "jointcd",
    "year",
    "date",
    "accidenttype",
    "stateabbr",
    "countyname",
    "trainspeed",
    "primaryaccidentcausecode",
    "primaryaccidentcause",
    "hazmatreleasedcars",
    "totalpersonskilled",
    "totalpersonsinjured",
    "totaldamagecost",
    "latitude",
    "longitude",
]
FORM57_COLUMNS = [
    "railroadcode",
    "railroadname",
    "incidentnumber",
    "year",
    "date",
    "gradecrossingid",
    "statename",
    "countyname",
    "cityname",
    "highwayname",
    "publicprivate",
    "highwayuser",
    "estimatedvehiclespeed",
    "trainspeed",
    "crossingwarning",
    "form54filed",
    "totalkilledform57",
    "totalinjuredform57",
]
FORM54_URL = (
    "https://data.transportation.gov/resource/85tf-25kj.csv"
    f"?$select={','.join(FORM54_COLUMNS)}"
    "&$where=year=%272024%27"
    "&$order=reportingrailroadcode,accidentnumber,jointcd&$limit=50000"
)
FORM57_URL = (
    "https://data.transportation.gov/resource/7wn6-i5b9.csv"
    f"?$select={','.join(FORM57_COLUMNS)}"
    "&$where=year=%272024%27"
    "&$order=railroadcode,incidentnumber&$limit=50000"
)
BLOCKED_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
    "getvariable", "current_setting", "duckdb_settings", "duckdb_secrets",
}
READER_OPTIONS = '{"header":true,"all_varchar":true}'


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _table(table_id: str) -> dict:
    return next(table for table in _source()["tables"] if table["id"] == table_id)


def test_fra_safety_is_a_public_domain_socrata_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "socrata"
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["license_url"] == "https://www.usa.gov/government-works"
    assert "Federal Railroad Administration" in source["authority"]
    assert "85tf-25kj" in source["attribution"] and "7wn6-i5b9" in source["attribution"]
    assert source["release"]["latest"] == {
        "method": "static-soda-export",
        "url": "https://data.transportation.gov/resource/85tf-25kj.csv",
    }
    assert source["discovery"]["namespace"] == NAMESPACE
    assert [table["ref"] for table in source["tables"]] == [
        f"{NAMESPACE}.rail_equipment_accidents",
        f"{NAMESPACE}.grade_crossing_incidents",
    ]
    for key in ("description", "homepage", "tags", "topics", "coverage", "cadence", "ai", "duckdb"):
        assert key not in source, key


def test_fra_safety_discover_sql_yields_two_bounded_facade_rows() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]
    tokens = set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower()))
    assert not tokens & BLOCKED_TOKENS
    assert ";" not in discover_sql.rstrip().rstrip(";")

    rows = duckdb.connect().execute(discover_sql).fetchall()

    assert rows == [
        ("rail_equipment_accidents", "read_csv_auto", FORM54_URL, None, READER_OPTIONS),
        ("grade_crossing_incidents", "read_csv_auto", FORM57_URL, None, READER_OPTIONS),
    ]
    assert json.loads(READER_OPTIONS) == {"header": True, "all_varchar": True}
    for url in (FORM54_URL, FORM57_URL):
        assert "$where=year=%272024%27" in url
        assert "$limit=50000" in url
        assert "narrative" not in url


def test_fra_safety_validation_pairs_match_facade_samples() -> None:
    cases = [
        (
            "rail_equipment_accidents",
            FORM54_URL,
            "WHERE stateabbr = 'AK'",
            "ORDER BY reportingrailroadcode, accidentnumber, jointcd",
            ["reportingrailroadcode", "accidentnumber", "jointcd"],
        ),
        (
            "grade_crossing_incidents",
            FORM57_URL,
            "WHERE statename = 'VERMONT'",
            "ORDER BY railroadcode, incidentnumber",
            ["railroadcode", "incidentnumber"],
        ),
    ]
    for table_id, url, where, order_by, order_columns in cases:
        table = _table(table_id)
        validation = table["validations"][0]
        assert table["rows_basis"] == "sample"
        assert validation["id"] == table["ref"]
        assert validation["release"] == "latest"
        assert validation["source_release_floats"] is True
        assert validation["compare"] == "exact"
        assert validation["order_by"] == order_columns
        assert validation["limit"] == 10
        assert f"read_csv_auto('{url}', header = true, all_varchar = true)" in validation["direct_sql"]
        assert f"FROM {table['ref']}" in validation["odd_sql"]
        assert "httpfs" not in validation["odd_sql"]
        direct_select = validation["direct_sql"].split("SELECT", 1)[1].split("FROM", 1)[0]
        odd_select = validation["odd_sql"].split("SELECT", 1)[1].split("FROM", 1)[0]
        assert direct_select == odd_select
        for sql in (validation["direct_sql"], validation["odd_sql"]):
            assert where in sql
            assert order_by in sql
            assert "LIMIT 10" in sql


def test_fra_safety_columns_hint_are_selected_columns() -> None:
    """The source-contract canary checks every columns_hint key as a real column name."""
    assert list(_table("rail_equipment_accidents")["columns_hint"]) == FORM54_COLUMNS
    assert list(_table("grade_crossing_incidents")["columns_hint"]) == FORM57_COLUMNS
    for table in _source()["tables"]:
        assert all(isinstance(value, str) and value for value in table["columns_hint"].values())


def test_fra_safety_warnings_are_strings_and_cover_traps() -> None:
    for table in _source()["tables"]:
        for key in ("ask_for", "warnings"):
            items = table[key]
            assert isinstance(items, list) and items
            assert all(isinstance(item, str) and len(item) > 20 for item in items), (table["id"], key)

    form54 = "\n".join(_table("rail_equipment_accidents")["warnings"]).casefold()
    assert "jointcd = '1'" in form54
    assert "accidentyear" in form54
    assert "threshold" in form54
    assert "all_varchar" in form54
    assert "parameterized socrata paging" in form54
    assert "row_count=2580" in form54

    form57 = "\n".join(_table("grade_crossing_incidents")["warnings"]).casefold()
    assert "full upper-case state name" in form57
    assert "form54filed" in form57
    assert "row_count=2268" in form57


def test_fra_safety_is_classified_as_us_transport() -> None:
    plan = load_plan(Path("docs/source-coverage.yml"))
    assert classify_source(SOURCE_ID, source_categories(SOURCE_ID), plan.classify) == ("transport", "us-national")
