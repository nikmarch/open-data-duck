from __future__ import annotations

import re
from pathlib import Path

from odd.registry import load_registry

ROW_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "cbp.encounters.nationwide"
NAMESPACE = "odd.cbp_encounters.latest"
DOCUMENT_PAGE = "https://www.cbp.gov/document/stats/nationwide-encounters"
FILES_BASE = "https://www.cbp.gov/sites/default/files/"
LATEST_RELEASE = "2026-12/nationwide-encounters-fy24-fy27-nov"
AOR_HREF_PATTERN = "'[0-9]{4}-[0-9]{2}/nationwide-encounters-[a-z0-9-]*-aor\\.csv'"
MONTH_LIST = "[''OCT'', ''NOV'', ''DEC'', ''JAN'', ''FEB'', ''MAR'', ''APR'', ''MAY'', ''JUN'', ''JUL'', ''AUG'', ''SEP'']"
TIME_COLUMNS = ["fiscal_year", "fiscal_year_label", "month_grouping", "month_abbv", "fiscal_month", "month_start"]
TABLES = {
    "encounters_by_aor": (
        "-aor.csv",
        [
            *TIME_COLUMNS,
            "component",
            "land_border_region",
            "area_of_responsibility",
            "aor_abbv",
            "demographic",
            "citizenship",
            "title_of_authority",
            "encounter_type",
            "encounter_count",
        ],
    ),
    "encounters_by_state": (
        "-state.csv",
        [*TIME_COLUMNS, "land_border_region", "state", "demographic", "citizenship", "title_of_authority", "encounter_count"],
    ),
}
VALIDATION_SHAPES = {
    "encounters_by_aor": (["month_abbv", "component"], "WHERE fiscal_year = 2025\n  AND land_border_region = 'Southwest Land Border'\n  AND month_abbv IN ('OCT', 'NOV', 'DEC')"),
    "encounters_by_state": (["state"], "WHERE fiscal_year = 2025\n  AND month_abbv = 'DEC'\n  AND land_border_region = 'Southwest Land Border'"),
}
# Mirrors the native ValidateSourceControlledSql token blocklist for source-controlled SQL.
BLOCKED_SOURCE_SQL_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
    "getvariable", "current_setting", "duckdb_settings", "duckdb_secrets",
}


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _table(table_id: str) -> dict:
    return next(table for table in _source()["tables"] if table["id"] == table_id)


def _assert_source_controlled_sql(sql: str) -> None:
    stripped = sql.strip().rstrip(";")
    assert ";" not in stripped
    tokens = set(re.findall(r"[A-Za-z0-9_]+", stripped.lower()))
    assert not tokens & BLOCKED_SOURCE_SQL_TOKENS


def test_cbp_encounters_is_a_public_domain_keyless_rolling_csv_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["license_url"] == "https://www.usa.gov/government-works"
    assert "U.S. Customs and Border Protection" in source["authority"]
    assert "Nationwide Encounters" in source["authority"]
    assert "public domain" in source["attribution"].casefold()
    assert DOCUMENT_PAGE in source["attribution"]
    assert "subject to change" in source["attribution"]
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert "auth" not in source
    assert "http" not in source
    assert [table["id"] for table in source["tables"]] == list(TABLES)


def test_cbp_encounters_latest_is_resolved_from_the_document_page_and_pinnable() -> None:
    """The CSV path changes every month, so `latest` is the newest -aor.csv href on the
    CBP document page and the release is the path stem shared by the -aor/-state pair."""
    release = _source()["release"]
    latest = release["latest"]

    assert latest["method"] == "html-listing"
    assert latest["url"] == DOCUMENT_PAGE
    assert f"FROM read_text('{DOCUMENT_PAGE}')" in latest["resolve_sql"]
    assert f"regexp_extract_all(content, {AOR_HREF_PATTERN})" in latest["resolve_sql"]
    assert "regexp_extract(max(m), '(.*)-aor\\.csv', 1) AS release" in latest["resolve_sql"]
    _assert_source_controlled_sql(latest["resolve_sql"])

    assert release["pinned"] == {"duckdb_setting": "cbp_encounters_release", "example": LATEST_RELEASE}
    assert isinstance(release["pinned"]["example"], str)


def test_cbp_encounters_discovery_types_both_rolling_files_through_the_sql_reader() -> None:
    discovery = _source()["discovery"]
    discover_sql = discovery["discover_sql"]

    assert discovery["namespace"] == NAMESPACE
    # cbp.gov over-answers range requests on -state.csv; the facade downloads whole (#1434).
    assert discovery["force_download"] is True
    assert discover_sql.count("'sql' AS reader") == 2
    assert discover_sql.strip().count(";") == 1 and discover_sql.strip().endswith(";")
    assert "http://" not in discover_sql
    _assert_source_controlled_sql(discover_sql)

    for table_id, (suffix, columns) in TABLES.items():
        assert f"SELECT '{table_id}' AS name" in discover_sql
        assert f"read_csv(''{FILES_BASE}{{release}}{suffix}'', header = true, all_varchar = true)" in discover_sql
        for column in columns:
            assert f" AS {column}" in discover_sql, column

    # Upstream "Fiscal Year" is text because of '2027 (FYTD)'; the facade parses the year,
    # keeps the label, casts the count, and derives fiscal_month / month_start.
    assert discover_sql.count('CAST(left("Fiscal Year", 4) AS INTEGER) AS fiscal_year') == 2
    assert discover_sql.count('"Fiscal Year" AS fiscal_year_label') == 2
    assert discover_sql.count('CAST("Encounter Count" AS BIGINT) AS encounter_count') == 2
    assert discover_sql.count(f'list_position({MONTH_LIST}, "Month (abbv)") AS fiscal_month') == 2
    assert discover_sql.count("make_date(") == 2
    assert discover_sql.count("+ 8) % 12 + 1") == 2
    # Only the AOR file carries component / AOR / encounter type; only the state file carries State.
    assert discover_sql.count("Component AS component") == 1
    assert discover_sql.count('"Encounter Type" AS encounter_type') == 1
    assert discover_sql.count("State AS state") == 1


def test_cbp_encounters_columns_hint_match_facade_columns() -> None:
    for table_id, (_, columns) in TABLES.items():
        table = _table(table_id)
        assert table["ref"] == f"{NAMESPACE}.{table_id}"
        assert list(table["columns_hint"]) == columns
        assert table["columns_hint"]["fiscal_year"].startswith("INTEGER ")
        assert "2027 (FYTD)" in table["columns_hint"]["fiscal_year_label"]
        assert "OCT = 1" in table["columns_hint"]["fiscal_month"]
        assert table["columns_hint"]["month_start"].startswith("DATE ")
        assert "2024-10-01" in table["columns_hint"]["month_start"]
        assert table["columns_hint"]["encounter_count"].startswith("BIGINT ")
        assert "sum it" in table["columns_hint"]["encounter_count"]
        assert "Title 42" in table["columns_hint"]["title_of_authority"]
        assert table["rows_basis"] == "full"
        assert ROW_DATE.fullmatch(table["rows_as_of"])

    assert _table("encounters_by_aor")["rows_estimate"] > 0
    assert _table("encounters_by_state")["rows_estimate"] > 0
    assert "41 distinct" in _table("encounters_by_aor")["columns_hint"]["area_of_responsibility"]
    assert "49 distinct" in _table("encounters_by_state")["columns_hint"]["state"]


def test_cbp_encounters_validation_pairs_resolve_the_same_latest_url_as_discovery() -> None:
    for table_id, (order_by, where) in VALIDATION_SHAPES.items():
        table = _table(table_id)
        suffix, _ = TABLES[table_id]
        [validation] = table["validations"]
        assert validation["id"] == table["ref"]
        assert validation["release"] == "latest"
        assert validation["source_release_floats"] is True
        assert "source_release" not in validation
        assert validation["compare"] == "exact"
        assert validation["order_by"] == order_by
        assert validation["limit"] == 10

        direct_sql = validation["direct_sql"]
        assert "INSTALL httpfs;\nLOAD httpfs;\nSET force_download = true;" in direct_sql
        assert f"FROM read_text('{DOCUMENT_PAGE}')" in direct_sql
        assert f"regexp_extract_all(content, {AOR_HREF_PATTERN})" in direct_sql
        assert f"'{FILES_BASE}' || regexp_extract(max(m), '(.*)-aor\\.csv', 1) || '{suffix}'" in direct_sql
        assert "header = true, all_varchar = true" in direct_sql
        assert 'sum(CAST("Encounter Count" AS BIGINT)) AS encounters' in direct_sql
        assert """left("Fiscal Year", 4) = '2025'""" in direct_sql
        assert '"Land Border Region" = \'Southwest Land Border\'' in direct_sql

        odd_sql = validation["odd_sql"]
        assert "ATTACH ':memory:' AS odd (TYPE open_data_duck);" in odd_sql
        assert f"FROM {table['ref']}" in odd_sql
        assert "read_csv" not in odd_sql and "read_text" not in odd_sql
        assert "sum(encounter_count) AS encounters" in odd_sql
        assert where in odd_sql
        for sql in (direct_sql, odd_sql):
            assert "GROUP BY ALL" in sql
            assert f"ORDER BY {', '.join(order_by)}" in sql
            assert "LIMIT 10" in sql

    # The facade never asks the user to SET anything; the source declares the whole-file read.
    for table_id in ("encounters_by_aor", "encounters_by_state"):
        assert "force_download" not in _table(table_id)["validations"][0]["odd_sql"]


def test_cbp_encounters_warns_about_fiscal_months_rolling_window_and_revisions() -> None:
    aor = _table("encounters_by_aor")
    aor_warnings = "\n".join(aor["warnings"])
    assert "sum(encounter_count)" in aor_warnings
    assert "Fiscal years start in October" in aor_warnings
    assert "2027 (FYTD)" in aor_warnings
    assert "Rolling window" in aor_warnings
    assert "SET VARIABLE cbp_encounters_release" in aor_warnings
    assert "assets/documents/2023-Nov/nationwide-encounters-fy20-fy23" in aor_warnings
    assert "revised month to month" in aor_warnings
    assert "Title 42" in aor_warnings and "March 2020 to May 2023" in aor_warnings
    assert "'OTHER'" in aor_warnings
    assert "downloads each file whole" in aor_warnings
    assert "bts.border-crossing-entry" in aor_warnings
    assert "Smoke sample on 2026-12-22" in aor_warnings and "4,030,488" in aor_warnings
    assert any("pin" in item for item in aor["ask_for"])

    state = _table("encounters_by_state")
    state_warnings = "\n".join(state["warnings"])
    assert "force_download" not in state_warnings
    assert "downloads this file whole" in state_warnings
    assert "No component" in state_warnings and "encounters_by_aor" in state_warnings
    assert "Fiscal years start in October" in state_warnings
    assert "Rolling four-fiscal-year window" in state_warnings
    assert "Smoke sample on 2026-12-22" in state_warnings and "TX 50,139" in state_warnings
    assert any("more than one region" in item for item in state["ask_for"])


def test_cbp_encounters_namespace_and_validation_ids_are_unique() -> None:
    registry = load_registry(REGISTRY_PATH)
    namespace_refs = [
        table["ref"]
        for source in registry["sources"]
        if (source.get("discovery") or {}).get("namespace") == NAMESPACE
        for table in source["tables"]
        if table.get("ref")
    ]
    assert namespace_refs == [f"{NAMESPACE}.{table_id}" for table_id in TABLES]

    validation_ids = [
        validation["id"]
        for source in registry["sources"]
        if source["id"] == SOURCE_ID
        for table in source["tables"]
        for validation in table.get("validations", [])
    ]
    assert validation_ids == namespace_refs
    assert len(set(validation_ids)) == len(validation_ids)
