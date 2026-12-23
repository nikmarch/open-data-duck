from __future__ import annotations

import json
import re
from pathlib import Path

import duckdb

from odd.registry import load_registry
from odd.source_coverage import classify_source, load_plan, source_categories


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "fjc.judges"
NAMESPACE = "odd.fjc_judges.latest"
BASE_URL = "https://www.fjc.gov/sites/default/files/history/"
SERVICE_URL = f"{BASE_URL}federal-judicial-service.csv"
JUDGES_URL = f"{BASE_URL}judges.csv"
DEMOGRAPHICS_URL = f"{BASE_URL}demographics.csv"
BLOCKED_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
    "getvariable", "current_setting", "duckdb_settings", "duckdb_secrets",
}
# Published headers of federal-judicial-service.csv (30 columns) in file order.
SERVICE_COLUMNS = [
    "nid", "Sequence", "Judge Name", "Court Type", "Court Name", "Appointment Title",
    "Appointing President", "Party of Appointing President", "Reappointing President",
    "Party of Reappointing President", "ABA Rating", "Seat ID", "Statute Authorizing New Seat",
    "Recess Appointment Date", "Nomination Date", "Committee Referral Date", "Hearing Date",
    "Judiciary Committee Action", "Committee Action Date", "Senate Vote Type", "Ayes/Nays",
    "Confirmation Date", "Commission Date", "Service as Chief Judge, Begin",
    "Service as Chief Judge, End", "2nd Service as Chief Judge, Begin",
    "2nd Service as Chief Judge, End", "Senior Status Date", "Termination", "Termination Date",
]
# Published headers of demographics.csv (18 columns), which are also the first 18 of judges.csv.
DEMOGRAPHIC_COLUMNS = [
    "nid", "jid", "Last Name", "First Name", "Middle Name", "Suffix", "Birth Month", "Birth Day",
    "Birth Year", "Birth City", "Birth State", "Death Month", "Death Day", "Death Year",
    "Death City", "Death State", "Gender", "Race or Ethnicity",
]


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _table(table_id: str) -> dict:
    return next(table for table in _source()["tables"] if table["id"] == table_id)


def test_fjc_judges_is_a_keyless_public_domain_csv_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["license_url"] == "https://www.usa.gov/government-works"
    assert "17 U.S.C. §105" in source["attribution"]
    assert "Federal Judicial Center" in source["attribution"]
    assert "Federal Judicial Center" in source["authority"]
    assert source["release"]["latest"]["method"] == "static-daily-regenerated-csv"
    assert source["release"]["latest"]["url"].startswith("https://www.fjc.gov/history/judges/")
    assert "resolve_sql" not in source["release"]["latest"]
    assert source["discovery"]["namespace"] == NAMESPACE
    assert [table["id"] for table in source["tables"]] == ["judicial_service", "judges", "demographics"]
    assert [table["ref"] for table in source["tables"]] == [
        f"{NAMESPACE}.judicial_service",
        f"{NAMESPACE}.judges",
        f"{NAMESPACE}.demographics",
    ]
    for key in ("description", "homepage", "tags", "topics", "coverage", "cadence", "ai", "duckdb"):
        assert key not in source, key


def test_fjc_judges_discovery_exposes_three_csv_files() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]

    assert "'judicial_service' AS name" in discover_sql
    assert "'judges'" in discover_sql
    assert "'demographics'" in discover_sql
    assert "'read_csv' AS reader" in discover_sql
    for url in (SERVICE_URL, JUDGES_URL, DEMOGRAPHICS_URL):
        assert f"'{url}'" in discover_sql
    options = re.findall(r"'(\{.*?\})'", discover_sql)
    assert [json.loads(option) for option in options] == [{"header": True}] * 3
    assert ";" not in discover_sql.rstrip().rstrip(";")
    tokens = set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower()))
    assert not tokens & BLOCKED_TOKENS


def test_fjc_judges_discovery_rows_parse_in_plain_duckdb() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]

    rows = duckdb.connect().execute(discover_sql).fetchall()

    assert [(row[0], row[1], row[2], row[3]) for row in rows] == [
        ("judicial_service", "read_csv", SERVICE_URL, None),
        ("judges", "read_csv", JUDGES_URL, None),
        ("demographics", "read_csv", DEMOGRAPHICS_URL, None),
    ]
    assert [json.loads(row[4]) for row in rows] == [{"header": True}] * 3


def test_fjc_judges_judicial_service_validation_pair_matches_issue() -> None:
    table = _table("judicial_service")
    validation = table["validations"][0]

    assert table["rows_estimate"] == 4800
    assert table["rows_basis"] == "full"
    assert validation["id"] == table["ref"] == f"{NAMESPACE}.judicial_service"
    assert validation["release"] == "latest"
    assert validation["source_release_floats"] is True
    assert validation["compare"] == "exact"
    assert validation["order_by"] == ["president"]
    assert validation["limit"] == 3
    assert f"read_csv('{SERVICE_URL}')" in validation["direct_sql"]
    assert "INSTALL httpfs; LOAD httpfs;" in validation["direct_sql"]
    assert f"FROM {table['ref']}" in validation["odd_sql"]
    assert "httpfs" not in validation["odd_sql"]
    for sql in (validation["direct_sql"], validation["odd_sql"]):
        assert 'SELECT "Appointing President" AS president, count(*) AS appointments, count(DISTINCT nid) AS judges' in sql
        assert "WHERE \"Court Type\" = 'U.S. District Court'" in sql
        assert "IN ('William J. Clinton', 'George W. Bush', 'Barack Obama')" in sql
        assert "GROUP BY 1" in sql
        assert "ORDER BY 1" in sql
        assert "LIMIT 3" in sql


def test_fjc_judges_judges_validation_pair_is_first_supreme_court_commissions() -> None:
    table = _table("judges")
    validation = table["validations"][0]

    assert table["rows_estimate"] == 4098
    assert validation["id"] == table["ref"] == f"{NAMESPACE}.judges"
    assert validation["release"] == "latest"
    assert validation["source_release_floats"] is True
    assert validation["compare"] == "exact"
    assert validation["order_by"] == ["commission_date", "nid"]
    assert validation["limit"] == 3
    assert f"read_csv('{JUDGES_URL}')" in validation["direct_sql"]
    assert f"FROM {table['ref']}" in validation["odd_sql"]
    for sql in (validation["direct_sql"], validation["odd_sql"]):
        assert "WHERE \"Court Type (1)\" = 'Supreme Court'" in sql
        assert '"Commission Date (1)" AS commission_date' in sql
        assert "ORDER BY commission_date, nid" in sql


def test_fjc_judges_demographics_validation_pair_is_pre_1800_deaths() -> None:
    table = _table("demographics")
    validation = table["validations"][0]

    assert table["rows_estimate"] == 4098
    assert validation["id"] == table["ref"] == f"{NAMESPACE}.demographics"
    assert validation["release"] == "latest"
    assert validation["source_release_floats"] is True
    assert validation["compare"] == "exact"
    assert validation["order_by"] == ["nid"]
    assert validation["limit"] == 3
    assert f"read_csv('{DEMOGRAPHICS_URL}')" in validation["direct_sql"]
    assert f"FROM {table['ref']}" in validation["odd_sql"]
    for sql in (validation["direct_sql"], validation["odd_sql"]):
        assert 'WHERE "Death Year" < 1800' in sql
        assert "ORDER BY nid" in sql


def test_fjc_judges_columns_hints_are_published_headers() -> None:
    """The source-contract canary checks every columns_hint key as a real column name."""
    service = _table("judicial_service")
    judges = _table("judges")
    demographics = _table("demographics")

    assert set(service["columns_hint"]) <= set(SERVICE_COLUMNS)
    assert set(demographics["columns_hint"]) <= set(DEMOGRAPHIC_COLUMNS)
    judges_hint = set(judges["columns_hint"])
    repeated_group_one = {
        "Court Type (1)", "Court Name (1)", "Appointing President (1)",
        "Party of Appointing President (1)", "Commission Date (1)", "Termination (1)",
    }
    assert judges_hint <= set(DEMOGRAPHIC_COLUMNS) | repeated_group_one | {"Professional Career"}
    for table in (service, judges, demographics):
        assert "nid" in table["columns_hint"]
        assert all(isinstance(key, str) and key.strip() == key for key in table["columns_hint"])


def test_fjc_judges_warnings_cover_quoting_floating_file_and_judge_counts() -> None:
    service_warnings = "\n".join(_table("judicial_service")["warnings"]).casefold()
    assert "double-quote" in service_warnings
    assert "distinct nid" in service_warnings
    assert "regenerated in place" in service_warnings
    assert "ayes/nays" in service_warnings
    assert "leading space" in service_warnings
    assert 'termination date" is null' in service_warnings

    judges_warnings = "\n".join(_table("judges")["warnings"]).casefold()
    assert "201 columns" in judges_warnings
    assert "prefer judicial_service" in judges_warnings
    assert "ca. 1793" in judges_warnings

    demographics_warnings = "\n".join(_table("demographics")["warnings"]).casefold()
    assert "join judicial_service on nid" in demographics_warnings
    assert "try_cast" in demographics_warnings


def test_fjc_judges_warnings_are_strings_not_split_lists() -> None:
    """Unquoted commas or colons in YAML inline lists silently split or re-type prose items."""
    for table in _source()["tables"]:
        for key in ("ask_for", "warnings"):
            items = table[key]
            assert isinstance(items, list) and items
            assert all(isinstance(item, str) and len(item) > 20 for item in items), (table["id"], key)
        assert all(isinstance(value, str) for value in table["columns_hint"].values())


def test_fjc_judges_is_classified_as_us_crime_justice() -> None:
    plan = load_plan(Path("docs/source-coverage.yml"))
    assert classify_source(SOURCE_ID, source_categories(SOURCE_ID), plan.classify) == ("crime-justice", "us-national")
