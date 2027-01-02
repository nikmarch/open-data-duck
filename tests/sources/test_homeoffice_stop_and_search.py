from __future__ import annotations

import re
from pathlib import Path

import duckdb

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "homeoffice.stop-and-search"
NAMESPACE = "odd.homeoffice_stop_and_search.latest"
MEDIA_URL = "https://assets.publishing.service.gov.uk/media/"
RELEASES = [f"fy{year}_{(year + 1) % 100:02d}" for year in range(2021, 2026)]
COLUMNS = [
    "financial_year", "financial_year_quarter", "geocode", "police_force_area", "region", "legislation",
    "reason_for_search", "outcome", "outcome_linked", "self_defined_ethnicity", "self_defined_ethnicity_group",
    "officer_defined_ethnicity", "combined_ethnicity", "sex", "age_group", "clothing_removal", "searches",
]
# Union of the 'Raw data' headers across the five workbooks (14 columns in 2021/22, 17 in 2025/26).
RAW_COLUMNS = [
    "financial_year", "financial_year_quarter", "geocode", "police_force_area", "region", "legislation",
    "reason_for_search", "outcome", "link", "outcome_linked", "self_defined_ethnicity",
    "self_defined_ethnicity_group", "officer_defined_ethnicity", "combined_ethnicity", "sex", "age_group",
    "clothing_removal", "number_of_searches",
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


def test_homeoffice_stop_and_search_is_a_keyless_ogl_xlsx_source_with_yearly_releases() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["categories"] == ["crime-justice"]
    assert source["license_url"] == "https://www.nationalarchives.gov.uk/doc/open-government-licence/version/3/"
    assert "Open Government Licence v3.0" in source["attribution"]
    assert "Crown copyright" in source["attribution"]
    assert "Changes:" in source["attribution"]
    assert "Home Office" in source["authority"]
    assert source["requirements"] == {"duckdb_extensions": ["httpfs", "excel"]}
    assert source["discovery"]["namespace"] == NAMESPACE
    assert source["discovery"]["force_download"] is True

    release = source["release"]
    assert release["latest"]["resolve_sql"].strip() == "SELECT 'fy2025_26' AS release;"
    assert release["latest"]["source_release"] == "2025/26"
    assert release["pinned"] == {"duckdb_setting": "homeoffice_stop_and_search_year", "example": "fy2024_25"}


def test_homeoffice_stop_and_search_discovery_maps_each_year_to_one_pinned_workbook() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]
    # Native ValidateSourceControlledSql rejects any semicolon and blocked tokens
    # in both the discovery SQL and the reader SQL it emits.
    assert discover_sql.count(";") == 1
    assert not set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower())) & BLOCKED_TOKENS

    urls = set()
    for release in RELEASES:
        ((name, reader, path, layer, options),) = _discovery_rows(release)
        assert (name, reader, layer, options) == ("searches", "sql", None, None)
        assert ";" not in path
        assert not set(re.findall(r"[A-Za-z0-9_]+", path.lower())) & BLOCKED_TOKENS
        match = re.search(
            r"FROM (read_xlsx\('([^']+)', sheet = 'Raw data', header = true, all_varchar = true\)) "
            r"WHERE financial_year IS NOT NULL$",
            path,
        )
        assert match is not None, path
        read_call, url = match.groups()
        assert url.startswith(MEDIA_URL) and url.endswith(".xlsx")
        urls.add(url)
        # Every release yields the same 17 columns in the same order, whatever the
        # workbook's own header: bind the reader SQL against a stub with every raw column.
        stub = "(SELECT " + ", ".join(f"NULL::VARCHAR AS {column}" for column in RAW_COLUMNS) + ")"
        described = duckdb.connect().execute("DESCRIBE " + path.replace(read_call, stub)).fetchall()
        assert [row[0] for row in described] == COLUMNS, release
        assert {row[1] for row in described} == {"VARCHAR", "INTEGER", "BIGINT"}
        assert "TRY_CAST(number_of_searches AS BIGINT) AS searches" in path
        assert "TRY_CAST(financial_year_quarter AS INTEGER) AS financial_year_quarter" in path
        assert "nullif(nullif(geocode, '0'), '[x]') AS geocode" in path
        # 'link' became 'outcome_linked' in 2025/26; the older years have no
        # officer-defined or combined ethnicity, and clothing removal is new in 2025/26.
        if release == "fy2025_26":
            assert "outcome, outcome_linked AS outcome_linked," in path
            assert "clothing_removal::VARCHAR AS clothing_removal" in path
        else:
            assert "outcome, link AS outcome_linked," in path
            assert "NULL::VARCHAR AS clothing_removal" in path
        if release in ("fy2021_22", "fy2022_23"):
            assert "NULL::VARCHAR AS officer_defined_ethnicity, NULL::VARCHAR AS combined_ethnicity" in path
        else:
            assert "nullif(officer_defined_ethnicity, '')::VARCHAR AS officer_defined_ethnicity" in path
            assert "combined_ethnicity::VARCHAR AS combined_ethnicity" in path
    assert len(urls) == len(RELEASES)

    # Unknown years and malformed ids yield NULL paths, so the facade reports
    # "no table" instead of a 404.
    for release in ("fy2020_21", "fy2026_27", "latest", "2025/26", "fy2025-26"):
        assert [row[2] for row in _discovery_rows(release)] == [None]


def test_homeoffice_stop_and_search_table_has_a_matching_validation_pair() -> None:
    table = _table()
    assert table["id"] == "searches"
    assert table["ref"] == f"{NAMESPACE}.searches"
    assert table["rows_basis"] == "full"
    assert list(table["columns_hint"]) == COLUMNS

    (validation,) = table["validations"]
    assert validation["id"] == "odd.homeoffice_stop_and_search.fy2025_26.searches"
    assert validation["release"] == "fy2025_26"
    assert validation["source_release"] == "2025/26"
    assert validation["compare"] == "exact"
    assert validation["limit"] == 3
    assert validation["order_by"] == ["outcome"]

    direct_sql, odd_sql = validation["direct_sql"], validation["odd_sql"]
    assert "FROM odd.homeoffice_stop_and_search.fy2025_26.searches\n" in odd_sql
    assert "read_" not in odd_sql
    assert "force_download" not in odd_sql
    assert "SET force_download = true;" in direct_sql
    assert "INSTALL excel;" in direct_sql
    assert "sum(TRY_CAST(number_of_searches AS BIGINT)) AS searches" in direct_sql
    assert "sum(searches) AS searches" in odd_sql

    # The direct control reads the same workbook and sheet the facade maps fy2025_26 to.
    ((_, _, path, _, _),) = _discovery_rows("fy2025_26")
    read_call = re.search(r"read_xlsx\([^)]*\)", path)
    assert read_call is not None
    assert read_call.group(0) in direct_sql
    assert _after_from(direct_sql) == _after_from(odd_sql)


def test_homeoffice_stop_and_search_warnings_cover_sums_year_breaks_and_whole_file_reads() -> None:
    table = _table()
    warnings = "\n".join(table["warnings"])
    assert "force_download" not in warnings
    assert "downloads and parses the whole" in warnings
    assert "sum(searches), never count(*)" in warnings
    assert "counts, not rates" in warnings
    assert "SET VARIABLE homeoffice_stop_and_search_year = 'fy2024_25'" in warnings
    assert "odd.homeoffice_stop_and_search.fy2024_25.searches" in warnings
    assert "2006/07-2020/21" in warnings
    assert "NULL for all of 2021/22 and 2022/23" in warnings
    assert "'21 - 30 years'" in warnings
    assert "Title Case" in warnings
    assert "Gloucestershire" in warnings and "North Wales" in warnings
    assert "homeoffice.crime_outcomes" in warnings and "police_uk.street_crimes" in warnings
    assert "Open Government Licence v3.0" in warnings
    assert any("fy2025_26 is the default" in item for item in table["ask_for"])
    assert "British Transport Police" in table["columns_hint"]["geocode"]
    assert "vehicle search" in table["columns_hint"]["age_group"]
