from __future__ import annotations

import json
import re
from pathlib import Path

import duckdb
import yaml

from odd.registry import load_registry
from odd.source_coverage import source_categories


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "census.cps-voting"
NAMESPACE = "odd.census_cps_voting.x2024"
TABLE_REF = f"{NAMESPACE}.persons"
FILE_URL = "https://www2.census.gov/programs-surveys/cps/datasets/2024/supp/nov24pub.csv"
BLOCKED_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
    "getvariable", "current_setting", "duckdb_settings", "duckdb_secrets",
}
# Columns the issue names as the practical core of the 406-column file. The
# source-contract canary checks every columns_hint key against the live header.
CORE_COLUMNS = [
    "HRHHID",
    "HRHHID2",
    "PULINENO",
    "HRINTSTA",
    "HRYEAR4",
    "HRMONTH",
    "GESTFIPS",
    "PRTAGE",
    "PESEX",
    "PTDTRACE",
    "PEHSPNON",
    "PEEDUCA",
    "HEFAMINC",
    "PRCITSHP",
    "PRPERTYP",
    "PES1",
    "PES2",
    "PES3",
    "PES4",
    "PES5",
    "PES6",
    "PWSSWGT",
]
UNIVERSE_FILTER = "WHERE PRTAGE >= 18 AND PRCITSHP IN (1, 2, 3, 4) AND GESTFIPS IN (6, 10, 56)"


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _table() -> dict:
    source = _source()
    assert len(source["tables"]) == 1
    return source["tables"][0]


def test_census_cps_voting_is_a_pinned_2024_public_domain_csv_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["license_url"] == "https://www.usa.gov/government-works"
    assert "public domain" in source["attribution"]
    assert "nov24pub.csv" in source["attribution"]
    assert "not administrative vote counts" in source["attribution"]
    assert "Bureau of Labor Statistics" in source["authority"]
    assert source["release"]["latest"]["url"] == FILE_URL
    assert source["release"]["latest"]["source_release"] == "2024"
    assert source["discovery"]["namespace"] == NAMESPACE
    assert _table()["id"] == "persons"
    assert _table()["ref"] == TABLE_REF


def test_census_cps_voting_discovery_is_a_plain_read_csv_row() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]

    assert "'persons' AS name" in discover_sql
    assert "'read_csv' AS reader" in discover_sql
    assert f"'{FILE_URL}' AS path" in discover_sql
    options = re.findall(r"'(\{.*?\})'", discover_sql)
    assert [json.loads(option) for option in options] == [{"header": True}]
    assert ";" not in discover_sql.rstrip().rstrip(";")
    tokens = set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower()))
    assert not tokens & BLOCKED_TOKENS

    rows = duckdb.connect().execute(discover_sql).fetchall()
    assert [(row[0], row[1], row[2], row[3]) for row in rows] == [("persons", "read_csv", FILE_URL, None)]


def test_census_cps_voting_validation_pair_matches_issue() -> None:
    table = _table()
    validation = table["validations"][0]

    assert len(table["validations"]) == 1
    assert table["rows_estimate"] == 126686
    assert table["rows_basis"] == "full"
    assert validation["id"] == TABLE_REF
    assert validation["release"] == "x2024"
    assert validation["source_release"] == "2024"
    assert validation["compare"] == "exact"
    assert validation["order_by"] == ["GESTFIPS"]
    assert validation["limit"] == 3
    assert f"read_csv('{FILE_URL}', header = true)" in validation["direct_sql"]
    assert "LOAD httpfs;" in validation["direct_sql"]
    assert f"FROM {TABLE_REF}" in validation["odd_sql"]
    assert "httpfs" not in validation["odd_sql"]
    assert "read_csv" not in validation["odd_sql"]
    for sql in (validation["direct_sql"], validation["odd_sql"]):
        assert "count(*) AS citizens_18plus" in sql
        assert "round(sum(PWSSWGT) / 10000) AS weighted_citizens" in sql
        assert "round(sum(PWSSWGT) FILTER (WHERE PES1 = 1) / 10000) AS weighted_voted" in sql
        assert "AS turnout_pct" in sql
        assert UNIVERSE_FILTER in sql
        assert "GROUP BY GESTFIPS" in sql
        assert "ORDER BY GESTFIPS" in sql
        assert "LIMIT 3" in sql


def test_census_cps_voting_columns_hint_cover_the_core_cps_variables() -> None:
    table = _table()
    columns_hint = table["columns_hint"]

    assert list(columns_hint) == CORE_COLUMNS
    assert "divide by 10000" in columns_hint["PWSSWGT"]
    assert "no leading zero" in columns_hint["GESTFIPS"]
    assert "PRCITSHP IN (1, 2, 3, 4)" in columns_hint["PRCITSHP"]
    assert "1 = yes, 2 = no" in columns_hint["PES1"]
    assert "HRHHID + HRHHID2 + PULINENO" in columns_hint["HRHHID"]
    for item in ("PES1", "PES2", "PES3", "PES4", "PES5", "PES6"):
        assert "PES" in item and columns_hint[item]


def test_census_cps_voting_warnings_and_ask_for_carry_the_universe_rules() -> None:
    table = _table()
    warnings = "\n".join(table["warnings"]).casefold()
    ask_for = "\n".join(table["ask_for"]).casefold()

    assert all(isinstance(item, str) for item in table["warnings"])
    assert all(isinstance(item, str) for item in table["ask_for"])
    assert "pwsswgt / 10000" in warnings
    assert "prtage >= 18 and prcitshp in (1, 2, 3, 4)" in warnings
    assert "non-voters in the denominator" in warnings
    assert "154,307,706" in warnings and "236,138,219" in warnings and "65.3 percent" in warnings
    assert "27,623" in warnings and "non-interview" in warnings
    assert "hrhhid + hrhhid2 + pulineno" in warnings
    assert "over-reporting" in warnings
    assert "medsl.elections_2024" in warnings
    assert "146 mb" in warnings
    assert "126,686 rows and 406 columns" in warnings
    assert "nov22pub.csv" in warnings
    assert "gestfips" in ask_for
    assert "pwsswgt / 10000" in ask_for
    assert "raw sample counts" in ask_for


def test_census_cps_voting_source_coverage_classifies_the_prefix_as_elections() -> None:
    coverage = yaml.safe_load(Path("docs/source-coverage.yml").read_text())

    assert coverage["classify"]["census.cps-voting"] == "us-national"
    assert source_categories("census.cps-voting")[0] == "elections"
    # The generic census. prefix maps to economy-labor; the longer prefix must win.
    assert coverage["classify"]["census."] == "us-national"
