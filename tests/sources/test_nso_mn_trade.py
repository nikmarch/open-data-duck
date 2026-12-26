from __future__ import annotations

import re
from pathlib import Path

import duckdb

from odd.registry import load_registry


SOURCE_ID = "nso_mn.trade"
NAMESPACE = "odd.nso_mn.latest"
BASE_URL = (
    "https://data.1212.mn/api/v1/en/NSO/Economy,%20environment/Foreign%20Trade/EXPORTS,%20IMPORTS,%20by%20country/"
)
# table id -> (PxWeb table, value column, code of China in that table)
TABLES = {
    "exports_by_country_annual": ("DT_NSO_1400_006V3.px", "exports_thousand_usd", "46"),
    "imports_by_country_annual": ("DT_NSO_1400_010V3.px", "imports_thousand_usd", "50"),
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


def _normalize(sql: str) -> str:
    return re.sub(r"\(\s+|\s+\)", lambda m: m.group().strip(), re.sub(r"\s+", " ", sql)).strip()


def test_nso_mn_trade_is_a_cc_by_pxweb_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["categories"] == ["trade"]
    assert source["geography"] == [{"level": "country", "code": "MN"}]
    assert source["license_url"] == "https://www.1212.mn/en/terms_of_use"
    assert "CC BY 4.0" in source["attribution"]
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["release"]["latest"] == {"method": "static-pxweb-v1-post-query", "url": BASE_URL}
    assert source["discovery"]["namespace"] == NAMESPACE
    assert list(_tables()) == list(TABLES)


def test_nso_mn_trade_facades_join_labels_from_the_same_table() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]
    assert not set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower())) & BLOCKED_TOKENS
    assert discover_sql.count(";") == 1

    rows = duckdb.connect().execute(discover_sql).fetchall()
    assert [(name, reader) for name, reader, _ in rows] == [(name, "sql") for name in TABLES]
    for name, _, sql in rows:
        px_table, value_column, _ = TABLES[name]
        # Codes differ between the two tables, so labels must come from the table being read.
        assert set(re.findall(r"https://[^']+", sql)) == {BASE_URL + px_table}
        assert f"read_json('{BASE_URL}{px_table}')" in sql
        assert f"open_data_pxweb_v1_post('{BASE_URL}{px_table}'," in sql
        # A code missing from the metadata must surface as a NULL label, not a dropped row.
        assert sql.count("LEFT JOIN") == 2
        assert f"AS {value_column} FROM" in sql


def test_nso_mn_trade_validation_pairs_match_the_facade() -> None:
    discovered = {row[0]: row[2] for row in duckdb.connect().execute(_source()["discovery"]["discover_sql"]).fetchall()}
    for table_id, table in _tables().items():
        value_column = TABLES[table_id][1]
        ref = f"{NAMESPACE}.{table_id}"
        assert table["ref"] == ref
        assert table["rows_estimate"] > 0
        assert list(table["columns_hint"]) == ["country_code", "country", "year_code", "year", value_column]

        (validation,) = table["validations"]
        assert validation["id"] == ref
        assert validation["compare"] == "exact"
        assert validation["order_by"] == ["country", "year"]
        direct_sql, odd_sql = validation["direct_sql"], validation["odd_sql"]
        assert f"FROM {ref}\n" in odd_sql
        assert "odd." not in direct_sql
        # The direct control is the facade query plus the filter.
        query = _normalize(direct_sql[direct_sql.index("WITH meta") : direct_sql.index("\nWHERE c.label")])
        assert query == _normalize(discovered[table_id])
        assert direct_sql[direct_sql.index("ORDER BY") :] == odd_sql[odd_sql.index("ORDER BY") :]


def test_nso_mn_trade_warnings_cover_the_pitfalls() -> None:
    for table_id, table in _tables().items():
        warnings = "\n".join(table["warnings"])
        assert "never sum the whole column" in warnings
        assert "country is not unique" in warnings
        assert f"China is '{TABLES[table_id][2]}' here" in warnings
        assert "thousand US dollars" in warnings
        assert "NULL as not published" in warnings
