from __future__ import annotations

import re
from pathlib import Path

import duckdb

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "censtatd_trade"
NAMESPACE = "odd.censtatd_trade.latest"
TABLE_IDS = ["total_exports_sitc5", "imports_sitc5"]
FILE_PREFIX = {"total_exports_sitc5": "TX_", "imports_sitc5": "IM_"}
BASE_URL = "https://tradeidds.censtatd.gov.hk/MetadataLink/Download/"
COLUMNS = [
    "year", "partner", "partner_zh", "sitc5", "sitc_desc", "sitc_desc_zh", "unit", "unit_zh",
    "quantity", "value_hkd_thousand",
]
BLOCKED_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
    "getvariable", "current_setting", "duckdb_settings", "duckdb_secrets",
}


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _tables() -> dict[str, dict]:
    return {table["id"]: table for table in _source()["tables"]}


def _discovery_rows(release: str) -> dict[str, tuple]:
    discover_sql = _source()["discovery"]["discover_sql"].replace("{release}", release)
    rows = duckdb.connect().execute(discover_sql.rstrip().rstrip(";")).fetchall()
    return {row[0]: row for row in rows}


def _select_list(sql: str) -> str:
    """Return the SELECT list (the lines before the FROM clause)."""
    start = sql.index("\nSELECT ")
    return sql[start : sql.index("\nFROM ", start)]


def _after_from(sql: str) -> str:
    """Return the clauses after the FROM target (WHERE / ORDER BY / LIMIT)."""
    match = re.search(r"\nWHERE ", sql)
    assert match is not None
    return sql[match.start() :]


def test_censtatd_trade_is_a_keyless_xlsx_source_with_yearly_releases() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["license_url"] == "https://tradeidds.censtatd.gov.hk/PageID/IntellProperty"
    assert "Census and Statistics Department" in source["attribution"]
    assert "Intellectual Property Rights Notice" in source["attribution"]
    assert "'@'" in source["attribution"]  # modifications must be indicated under the IPR notice
    assert "Trade-IDDS" in source["authority"]
    assert source["requirements"] == {"duckdb_extensions": ["httpfs", "excel"]}
    assert source["discovery"]["namespace"] == NAMESPACE
    assert list(_tables()) == TABLE_IDS

    release = source["release"]
    assert release["latest"]["resolve_sql"].strip() == "SELECT 'y2025' AS release;"
    assert release["latest"]["url"] == "https://tradeidds.censtatd.gov.hk/PageID/Download"
    assert release["latest"]["source_release"] == "2025"
    assert release["pinned"] == {"duckdb_setting": "censtatd_trade_year", "example": "y2024"}


def test_censtatd_trade_discovery_sql_is_safe_and_maps_each_year_to_its_files() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]
    # Native ValidateSourceControlledSql rejects any semicolon and blocked tokens
    # in both the discovery SQL and the per-table reader SQL it emits.
    assert discover_sql.count(";") == 1
    assert not set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower())) & BLOCKED_TOKENS

    for year in range(2018, 2026):
        rows = _discovery_rows(f"y{year}")
        assert list(rows) == TABLE_IDS
        for table_id, (name, reader, path, layer, options) in rows.items():
            assert reader == "sql" and layer is None and options is None
            assert ";" not in path
            assert not set(re.findall(r"[A-Za-z0-9_]+", path.lower())) & BLOCKED_TOKENS
            assert path.startswith(f"SELECT {year} AS year, #1 AS partner, #2 AS partner_zh, #3 AS sitc5, ")
            assert "TRY_CAST(#8 AS DOUBLE) AS quantity" in path
            assert "TRY_CAST(NULLIF(#9, '@') AS DOUBLE) AS value_hkd_thousand" in path
            assert path.endswith(
                f"FROM read_xlsx('{BASE_URL}{FILE_PREFIX[table_id]}{year}.xlsx', header = true, all_varchar = true)"
            )
            aliases = re.findall(r" AS ([a-z_0-9]+)", path.split(" FROM ")[0])
            assert aliases == COLUMNS

    # Years C&SD does not publish (IM_2017 / IM_2026 are 404) and malformed ids
    # yield NULL paths so the facade reports "no table" instead of a 404.
    for release in ("y2017", "latest", "2025", "x2025", "y20255"):
        assert all(row[2] is None for row in _discovery_rows(release).values())


def test_censtatd_trade_tables_have_matching_validation_pairs() -> None:
    for table_id, table in _tables().items():
        assert table["ref"] == f"{NAMESPACE}.{table_id}"
        assert table["rows_basis"] == "full"
        assert list(table["columns_hint"]) == COLUMNS
        (validation,) = table["validations"]
        assert validation["id"] == f"odd.censtatd_trade.y2025.{table_id}"
        assert validation["release"] == "y2025"
        assert validation["source_release"] == "2025"
        assert validation["compare"] == "exact"
        assert validation["limit"] == 5
        assert validation["order_by"] == ["value_hkd_thousand DESC NULLS LAST", "partner"]
        direct_sql, odd_sql = validation["direct_sql"], validation["odd_sql"]
        assert f"FROM odd.censtatd_trade.y2025.{table_id}\n" in odd_sql
        assert "read_" not in odd_sql
        # The host stalls DuckDB's range reads: the direct control sets force_download, the
        # facade gets it from discovery.force_download (#1434).
        assert _source()["discovery"]["force_download"] is True
        assert "force_download" not in odd_sql
        assert "SET force_download = true;" in direct_sql
        assert "INSTALL excel;" in direct_sql
        assert f"read_xlsx('{BASE_URL}{FILE_PREFIX[table_id]}2025.xlsx', header = true, all_varchar = true)" in direct_sql
        assert "TRY_CAST(NULLIF(#9, '@') AS DOUBLE) AS value_hkd_thousand" in direct_sql
        assert _after_from(direct_sql).replace("#3 = '97101'", "sitc5 = '97101'") == _after_from(odd_sql)
        direct_aliases = re.findall(r" AS ([a-z_0-9]+)", _select_list(direct_sql))
        assert direct_aliases == ["partner", "sitc5", "unit", "quantity", "value_hkd_thousand"]
        assert _select_list(odd_sql).strip() == "SELECT partner, sitc5, unit, quantity, value_hkd_thousand"


def test_censtatd_trade_hints_and_warnings_cover_whole_file_reads_units_and_partners() -> None:
    for table_id, table in _tables().items():
        hints = table["columns_hint"]
        assert "leading zeros" in hints["sitc5"]
        assert "HK$500" in hints["value_hkd_thousand"]
        assert "'-'" in hints["unit"]
        assert "CHINESE MAINLAND" in hints["partner"]

        warnings = "\n".join(table["warnings"])
        assert "force_download" not in warnings
        assert "downloads the whole" in warnings
        assert "SET VARIABLE censtatd_trade_year = 'y2024'" in warnings
        assert f"odd.censtatd_trade.y2024.{table_id}" in warnings
        assert "thousands of Hong Kong dollars" in warnings
        assert "never sum quantity across items" in warnings
        assert "country/territory of consignment" in warnings
        assert "Intellectual Property Rights Notice" in warnings
        assert "cepii.baci" in warnings and "singstat.trade" in warnings
        assert any("y2025 is the default" in item for item in table["ask_for"])

    exports_warnings = "\n".join(_tables()["total_exports_sitc5"]["warnings"])
    assert "domestic exports + re-exports" in exports_warnings
    assert "Desination" in exports_warnings
    imports_warnings = "\n".join(_tables()["imports_sitc5"]["warnings"])
    assert "'Supplier'" in imports_warnings
