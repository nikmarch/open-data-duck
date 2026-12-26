from __future__ import annotations

import re
from pathlib import Path

import duckdb

from odd.registry import load_registry


SOURCE_ID = "nbs_md.trade"
NAMESPACE = "odd.nbs_md.latest"
BASE_URL = (
    "https://statbank.statistica.md/PxWeb/api/v1/en/40%20Statistica%20economica/21%20EXT/EXT010/serii%20anuale/"
)
# table id -> (PxWeb table, PxWeb value column, facade value column, code of China, second code of Ukraine)
TABLES = {
    "exports_by_country_annual": ("EXT010200.px", "Export", "exports_thousand_usd", "52", "87"),
    "imports_by_country_annual": ("EXT010300.px", "Import", "imports_thousand_usd", "56", "104"),
}
BLOCKED_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
    "getvariable", "current_setting", "duckdb_settings", "duckdb_secrets",
}


def _source() -> dict:
    registry = load_registry(Path("registry/sources.yml"))
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _tables() -> dict[str, dict]:
    return {table["id"]: table for table in _source()["tables"]}


def test_nbs_md_trade_is_a_cc_by_pxweb_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["categories"] == ["trade"]
    assert source["geography"] == [{"level": "country", "code": "MD"}]
    assert source["license_url"].startswith("https://statistica.gov.md/en/terms-of-use-of-data")
    assert "CC BY 4.0" in source["attribution"]
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["release"]["latest"] == {"method": "static-pxweb-v1-post-query", "url": BASE_URL}
    assert source["discovery"]["namespace"] == NAMESPACE
    assert list(_tables()) == list(TABLES)


def test_nbs_md_trade_facades_send_one_post_and_avoid_blocked_words() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]
    # The PxWeb value columns are called Export and Import, which the native guard rejects.
    assert not set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower())) & BLOCKED_TOKENS
    assert discover_sql.count(";") == 1

    rows = duckdb.connect().execute(discover_sql).fetchall()
    assert [(name, reader) for name, reader, _ in rows] == [(name, "sql") for name in TABLES]
    for name, _, sql in rows:
        px_table, _, value_column, _, _ = TABLES[name]
        # The host answers bursts with HTTP 429, so a read must stay a single request.
        assert re.findall(r"https://[^']+", sql) == [BASE_URL + px_table]
        assert sql.count('"filter":"all"') == 2
        assert sql.endswith(f"AS t(country_code, year, {value_column})")


def test_nbs_md_trade_validation_pairs_check_the_renamed_columns() -> None:
    for table_id, table in _tables().items():
        px_table, px_column, value_column, _, _ = TABLES[table_id]
        ref = f"{NAMESPACE}.{table_id}"
        assert table["ref"] == ref
        assert list(table["columns_hint"]) == ["country_code", "year", value_column]

        (validation,) = table["validations"]
        assert validation["id"] == ref
        assert validation["compare"] == "exact"
        assert validation["order_by"] == ["country_code", "year"]
        direct_sql, odd_sql = validation["direct_sql"], validation["odd_sql"]
        # The facade renames by position; the control names the published columns.
        assert f'"Tari" AS country_code, "Ani" AS year, "{px_column}" AS {value_column}' in direct_sql
        assert BASE_URL + px_table in direct_sql
        assert "odd." not in direct_sql
        assert f"FROM {ref}\n" in odd_sql
        assert direct_sql[direct_sql.index("ORDER BY") :] == odd_sql[odd_sql.index("ORDER BY") :]
        direct_codes = re.search(r'"Tari","selection":\{"filter":"item","values":\[([^\]]+)\]', direct_sql).group(1)
        odd_codes = re.search(r"country_code IN \(([^)]+)\)", odd_sql).group(1)
        assert re.findall(r"\d+", direct_codes) == re.findall(r"\d+", odd_codes)


def test_nbs_md_trade_documents_codes_and_pitfalls() -> None:
    for table_id, table in _tables().items():
        _, _, _, china, ukraine = TABLES[table_id]
        codes = table["columns_hint"]["country_code"]
        for label in ("0 Total;", "35 Romania;", f"{china} China;", f"{ukraine} Ukraine;"):
            assert f" {label}" in codes
        # One entry per partner code, 29 years each.
        assert len(re.findall(r"(?:^|[;:] )\d+ ", codes)) * 29 == table["rows_estimate"]

        warnings = "\n".join(table["warnings"])
        assert "never sum the whole column" in warnings
        assert f"China is '{china}' here" in warnings
        assert f"'{ukraine}' (in other countries) from 2024" in warnings
        assert "Transnistria" in warnings
        assert "HTTP 429" in warnings
