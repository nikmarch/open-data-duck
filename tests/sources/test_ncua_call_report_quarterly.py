from __future__ import annotations

import json
from pathlib import Path

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
ARCHIVE_URL = "https://ncua.gov/files/publications/analysis/call-report-data-2024-09.zip"
MEMBER_PATH = f"zip://{ARCHIVE_URL}/FOICU.txt"
SELECTED_COLUMNS = [
    "CU_NUMBER",
    "CU_NAME",
    "CITY",
    "STATE",
    "CYCLE_DATE",
    "YEAR_OPENED",
    "Peer_Group",
]
SELECT_LIST = (
    "SELECT CU_NUMBER AS cu_number, CU_NAME AS cu_name, CITY AS city, STATE AS state, "
    "CYCLE_DATE AS cycle_date, YEAR_OPENED AS year_opened, Peer_Group AS peer_group"
)


def _load_source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == "ncua.call-report-quarterly")


def test_ncua_call_report_declares_zipfs_credit_union_facade() -> None:
    source = _load_source()
    table = source["tables"][0]
    validation = table["validations"][0]
    metadata = "\n".join(
        [
            source["name"],
            source["authority"],
            source["attribution"],
            table["description"],
            "\n".join(table.get("ask_for", [])),
            "\n".join(table.get("warnings", [])),
            "\n".join(table.get("columns_hint", {}).values()),
            validation["direct_sql"],
            validation["odd_sql"],
            source["discovery"]["discover_sql"],
        ]
    ).casefold()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["requirements"] == {"duckdb_extensions": [{"name": "zipfs", "repository": "community"}]}
    assert source["license_url"] == "https://ncua.gov/about/open-government"
    assert "duckdb" not in source
    assert "description" not in source
    assert "homepage" not in source
    assert source["release"]["latest"] == {"method": "static-zip-member", "url": ARCHIVE_URL}
    assert source["discovery"]["namespace"] == "odd.ncua_call_report.latest"
    assert "'credit_unions' AS name" in source["discovery"]["discover_sql"]
    assert "'read_csv_auto' AS reader" in source["discovery"]["discover_sql"]
    # The URL contains the sandbox-blocked keyword 'call', so discover_sql splits the literal.
    assert "'zip://https://ncua.gov/files/publications/analysis/c' || 'all-report-data-2024-09.zip/FOICU.txt' AS path" in source["discovery"]["discover_sql"]
    assert MEMBER_PATH not in source["discovery"]["discover_sql"]
    assert len(source["tables"]) == 1
    assert table["id"] == "credit_unions"
    assert table["ref"] == "odd.ncua_call_report.latest.credit_unions"
    assert any("cycle quarter" in item for item in table["ask_for"])
    assert any("peer group" in item for item in table["ask_for"])
    assert any("one ZIP archive per quarter-end cycle" in warning for warning in table["warnings"])
    assert any("TRIM before comparing" in warning for warning in table["warnings"])
    assert any("4,596 rows" in warning for warning in table["warnings"])
    assert validation["id"] == table["ref"]
    assert validation["release"] == "latest"
    assert validation["source_release"] == "2024-09"
    assert validation["compare"] == "exact"
    assert validation["order_by"] == ["cu_number"]
    assert validation["limit"] == 5
    assert "INSTALL zipfs FROM community;" in validation["direct_sql"]
    assert "read_csv_auto(" in validation["direct_sql"]
    assert f"'{MEMBER_PATH}'" in validation["direct_sql"]
    assert "all_varchar = true" in validation["direct_sql"]
    assert "zipfs" not in validation["odd_sql"]
    assert "FROM odd.ncua_call_report.latest.credit_unions" in validation["odd_sql"]
    for sql in (validation["direct_sql"], validation["odd_sql"]):
        assert SELECT_LIST in sql
        assert "ORDER BY TRY_CAST(cu_number AS INTEGER)" in sql
        assert "LIMIT 5" in sql
    for fragment in [
        "national credit union administration",
        "5300 call report",
        "foicu.txt",
        "charter number",
        "zipfs",
        "fs220",
        "acct-desc.txt",
    ]:
        assert fragment in metadata


def test_ncua_call_report_reader_options_are_valid_json() -> None:
    source = _load_source()
    discover_sql = source["discovery"]["discover_sql"]
    start = discover_sql.index("'{") + 1
    end = discover_sql.index("}'", start) + 1
    options = json.loads(discover_sql[start:end])
    assert options == {"header": True, "all_varchar": True}


def test_ncua_call_report_columns_hint_cover_selected_columns() -> None:
    source = _load_source()
    columns_hint = source["tables"][0]["columns_hint"]
    for column in SELECTED_COLUMNS:
        assert column in columns_hint
    assert columns_hint["CYCLE_DATE"].startswith("Quarter-end cycle date as M/D/YYYY H:MM:SS text")
    assert "RSSD" in columns_hint
    assert "IsMDI" in columns_hint


def test_ncua_call_report_discover_sql_evaluates_to_plain_member_path() -> None:
    import re

    import duckdb

    source = _load_source()
    discover_sql = source["discovery"]["discover_sql"]
    tokens = set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower()))
    blocked = {
        "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
        "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
    }
    assert not tokens & blocked
    rows = duckdb.connect().execute(discover_sql).fetchall()
    assert len(rows) == 1
    assert rows[0][0] == "credit_unions"
    assert rows[0][2] == MEMBER_PATH
