from __future__ import annotations

import json
import re
from pathlib import Path

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "census.sahie"
TABLE_REF = "odd.census_sahie.latest.estimates"
ZIP_URL = "https://www2.census.gov/programs-surveys/sahie/datasets/time-series/estimates-acs/sahie-2024-csv.zip"
MEMBER_PATH = f"zip://{ZIP_URL}/sahie_2024.csv"
BLOCKED_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
    "getvariable", "current_setting", "duckdb_settings", "duckdb_secrets",
}
SAHIE_COLUMNS = [
    "year", "version", "statefips", "countyfips", "geocat", "agecat", "racecat", "sexcat", "iprcat",
    "NIPR", "nipr_moe", "NUI", "nui_moe", "NIC", "nic_moe", "PCTUI", "pctui_moe", "PCTIC", "pctic_moe",
    "PCTELIG", "pctelig_moe", "PCTLIIC", "pctliic_moe", "state_name", "county_name",
]


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def test_census_sahie_is_a_pinned_2024_zipfs_csv_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["requirements"] == {"duckdb_extensions": [{"name": "zipfs", "repository": "community"}]}
    assert source["license_url"] == "https://www.census.gov/data/developers/about/terms-of-service.html"
    assert "sahie_2024.csv" in source["attribution"]
    assert source["release"]["latest"]["url"] == ZIP_URL
    assert source["discovery"]["namespace"] == "odd.census_sahie.latest"
    assert [table["id"] for table in source["tables"]] == ["estimates"]


def test_census_sahie_discovery_skips_preamble_and_reads_varchar() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]

    assert "'estimates' AS name" in discover_sql
    assert "'read_csv' AS reader" in discover_sql
    assert f"'{MEMBER_PATH}' AS path" in discover_sql
    match = re.search(r"'(\{.*\})' AS reader_options", discover_sql)
    assert match is not None
    options = json.loads(match.group(1))
    assert options == {"skip": 85, "header": True, "all_varchar": True}
    tokens = set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower()))
    assert not tokens & BLOCKED_TOKENS


def test_census_sahie_validation_pair_matches_issue() -> None:
    table = _source()["tables"][0]
    validation = table["validations"][0]

    assert table["ref"] == TABLE_REF
    assert validation["id"] == TABLE_REF
    assert validation["release"] == "latest"
    assert validation["source_release"] == "2024"
    assert validation["compare"] == "exact"
    assert validation["order_by"] == ["countyfips"]
    assert validation["limit"] == 5
    assert f"'{MEMBER_PATH}'" in validation["direct_sql"]
    assert "skip = 85, header = true, all_varchar = true" in validation["direct_sql"]
    assert f"FROM {TABLE_REF}" in validation["odd_sql"]
    assert "zipfs" not in validation["odd_sql"]
    for sql in (validation["direct_sql"], validation["odd_sql"]):
        assert "WHERE trim(statefips) = '02' AND trim(geocat) = '50'" in sql
        assert "AND agecat = '0' AND racecat = '0' AND sexcat = '0' AND iprcat = '0'" in sql
        assert "ORDER BY countyfips" in sql


def test_census_sahie_columns_hint_matches_published_header() -> None:
    """The source-contract canary compares columns_hint keys against the live schema."""
    table = _source()["tables"][0]

    assert list(table["columns_hint"]) == SAHIE_COLUMNS
    warnings = "\n".join(table["warnings"]).casefold()
    assert "trim()" in warnings
    assert "skip" in warnings and "differs by year" in warnings
    assert "column25" in warnings
    assert "3,144 county" in warnings
