from __future__ import annotations

import re
from pathlib import Path

import duckdb

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "homeoffice.crime_outcomes"
NAMESPACE = "odd.homeoffice_crime_outcomes.latest"
MEDIA_URL = "https://assets.publishing.service.gov.uk/media/"
RELEASES = [f"fy{year}_{(year + 1) % 100:02d}" for year in range(2014, 2027)]
COLUMNS = [
    "financial_year", "financial_quarter", "force_name", "offence_description", "offence_group",
    "offence_subgroup", "offence_code", "offence_code_expired", "outcome_description", "outcome_group",
    "outcome_type", "outcomes_recorded_in_quarter", "outcomes_closed_in_quarter",
]
BLOCKED_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
    "getvariable", "current_setting", "duckdb_settings", "duckdb_secrets",
}


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _table() -> dict:
    (table,) = _source()["tables"]
    return table


def _discovery_rows(release: str) -> list[tuple]:
    discover_sql = _source()["discovery"]["discover_sql"].replace("{release}", release)
    return duckdb.connect().execute(discover_sql.rstrip().rstrip(";")).fetchall()


def _after_from(sql: str) -> str:
    match = re.search(r"\nWHERE ", sql)
    assert match is not None
    return sql[match.start() :]


def test_homeoffice_crime_outcomes_is_a_keyless_ogl_xlsx_source_with_yearly_releases() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["license_url"] == "https://www.nationalarchives.gov.uk/doc/open-government-licence/version/3/"
    assert "Open Government Licence v3.0" in source["attribution"]
    assert "Crown copyright" in source["attribution"]
    assert "Changes:" in source["attribution"]
    assert "Home Office" in source["authority"]
    assert source["requirements"] == {"duckdb_extensions": ["httpfs", "excel"]}
    assert source["discovery"]["namespace"] == NAMESPACE

    release = source["release"]
    assert release["latest"]["resolve_sql"].strip() == "SELECT 'fy2025_26' AS release;"
    assert release["latest"]["source_release"] == "2025/26"
    assert release["pinned"] == {"duckdb_setting": "homeoffice_crime_outcomes_year", "example": "fy2024_25"}


def test_homeoffice_crime_outcomes_discovery_maps_each_year_to_one_pinned_workbook() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]
    # Native ValidateSourceControlledSql rejects any semicolon and blocked tokens
    # in both the discovery SQL and the reader SQL it emits.
    assert discover_sql.count(";") == 1
    assert not set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower())) & BLOCKED_TOKENS

    urls = set()
    for release in RELEASES:
        ((name, reader, path, layer, options),) = _discovery_rows(release)
        assert (name, reader, layer, options) == ("outcomes", "sql", None, None)
        assert ";" not in path
        assert not set(re.findall(r"[A-Za-z0-9_]+", path.lower())) & BLOCKED_TOKENS
        match = re.search(r"FROM read_xlsx\('([^']+)', sheet = '([^']+)', header = true, all_varchar = true\)$", path)
        assert match is not None, path
        url, sheet = match.groups()
        assert url.startswith(MEDIA_URL) and url.endswith(".xlsx")
        start, end = release[2:6], release[7:9]
        assert re.fullmatch(rf"Outcomes[ _]open[ _]data[ _]{start}[-_]{end}", sheet), sheet
        urls.add(url)
        aliases = re.findall(r" AS ([a-z_0-9]+)", path.split(" FROM read_xlsx")[0])
        assert aliases == COLUMNS
        assert "coalesce(\"Offence code expired\" = 'x', false) AS offence_code_expired" in path
        assert (
            'TRY_CAST("Outcomes for offences that were recorded in the quarter" AS BIGINT) AS outcomes_recorded_in_quarter'
            in path
        )
    assert len(urls) == len(RELEASES)

    # Unknown years and malformed ids yield NULL paths, so the facade reports
    # "no table" instead of a 404.
    for release in ("fy2013_14", "fy2027_28", "latest", "2025/26", "fy2025-26"):
        assert [row[2] for row in _discovery_rows(release)] == [None]


def test_homeoffice_crime_outcomes_table_has_a_matching_validation_pair() -> None:
    table = _table()
    assert table["id"] == "outcomes"
    assert table["ref"] == f"{NAMESPACE}.outcomes"
    assert table["rows_basis"] == "full"
    assert list(table["columns_hint"]) == COLUMNS

    (validation,) = table["validations"]
    assert validation["id"] == "odd.homeoffice_crime_outcomes.fy2025_26.outcomes"
    assert validation["release"] == "fy2025_26"
    assert validation["source_release"] == "2025/26"
    assert validation["compare"] == "exact"
    assert validation["limit"] == 5
    assert validation["order_by"] == ["outcomes DESC", "outcome_group"]

    direct_sql, odd_sql = validation["direct_sql"], validation["odd_sql"]
    assert "FROM odd.homeoffice_crime_outcomes.fy2025_26.outcomes\n" in odd_sql
    assert "read_" not in odd_sql
    assert _source()["discovery"]["force_download"] is True
    assert "force_download" not in odd_sql
    assert "SET force_download = true;" in direct_sql
    assert "INSTALL excel;" in direct_sql

    # The direct control reads the same workbook and sheet the facade maps fy2025_26 to.
    ((_, _, path, _, _),) = _discovery_rows("fy2025_26")
    read_call = re.search(r"read_xlsx\([^)]*\)", path)
    assert read_call is not None
    assert read_call.group(0) in direct_sql
    assert _after_from(direct_sql).replace('"Force Name"', "force_name").replace(
        '"Offence Subgroup"', "offence_subgroup"
    ) == _after_from(odd_sql)


def test_homeoffice_crime_outcomes_warnings_cover_measures_nulls_and_whole_file_reads() -> None:
    table = _table()
    warnings = "\n".join(table["warnings"])
    assert "force_download" not in warnings
    assert "downloads and parses the whole" in warnings
    assert "Never add them together" in warnings
    assert "NULL here, not 0" in warnings
    assert "SET VARIABLE homeoffice_crime_outcomes_year = 'fy2024_25'" in warnings
    assert "odd.homeoffice_crime_outcomes.fy2024_25.outcomes" in warnings
    assert "Q1 (April-June 2026) only" in warnings
    assert "police_uk.street_crimes" in warnings and "scotgov.recorded_crime" in warnings
    assert "Open Government Licence v3.0" in warnings
    assert any("fy2025_26 is the default" in item for item in table["ask_for"])
    assert "en dash" in table["columns_hint"]["outcome_description"]
