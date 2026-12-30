from __future__ import annotations

import re
from pathlib import Path

import duckdb

from odd.registry import load_registry


SOURCE_ID = "nso_mn.housing"
NAMESPACE = "odd.nso_mn.latest"
BASE_URL = "https://data.1212.mn/api/v1/en/NSO/Economy,%20environment/Housing%20price%20index/"
# table id -> (PxWeb table, facade columns)
TABLES = {
    "apartment_prices_monthly": (
        "DT_NSO_0300_00V4.px",
        ["indicator", "district", "month", "price_million_mnt_m2"],
    ),
    "apartment_rents_monthly": (
        "DT_NSO_0300_00V5.px",
        ["rooms", "district", "month", "rent_million_mnt"],
    ),
    "apartment_prices_quarterly": (
        "DT_NSO_0300_00V3.px",
        ["district", "quarter", "price_thousand_mnt_m2"],
    ),
    "housing_price_index": (
        "DT_NSO_0300_071V0.px",
        ["reference_period", "month", "price_index"],
    ),
    "housing_stock": (
        "DT_NSO_1700_001V1.px",
        ["indicator", "year", "area_thousand_m2"],
    ),
    "commissioned_dwellings": (
        "DT_NSO_1700_005V1.px",
        ["indicator", "ownership", "year", "area_thousand_m2"],
    ),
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


def _discovered() -> list[tuple[str, str, str]]:
    return duckdb.connect().execute(_source()["discovery"]["discover_sql"]).fetchall()


def _normalize(sql: str) -> str:
    return re.sub(r"\s+", " ", sql).strip()


def _label(table_id: str, column: str, published: str) -> object:
    """Evaluate the facade's label expression for one published PxWeb label."""
    sql = {name: path for name, _, path in _discovered()}[table_id]
    [cte] = re.findall(rf"(\w+)\.label AS {column}\b", sql)
    [expression] = re.findall(rf"\b{cte} AS \(\s*SELECT unnest\(v\.\"values\"\) AS code, (.+?) AS label FROM meta", sql)
    query = f"SELECT {expression.replace('unnest(v.valueTexts)', '$1')}"
    [(label,)] = duckdb.connect().execute(query, [published]).fetchall()
    return label


def test_nso_mn_housing_is_a_cc_by_pxweb_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["categories"] == ["property-housing"]
    assert source["geography"] == [{"level": "country", "code": "MN"}]
    assert source["license_url"] == "https://www.1212.mn/en/terms_of_use"
    assert "CC BY 4.0" in source["attribution"]
    assert all(px_table.removesuffix(".px") in source["attribution"] for px_table, _ in TABLES.values())
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["release"]["latest"] == {"method": "static-pxweb-v1-post-query", "url": BASE_URL}
    assert source["discovery"]["namespace"] == NAMESPACE
    assert list(_tables()) == list(TABLES)


def test_nso_mn_housing_facades_join_labels_from_the_same_table() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]
    assert not set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower())) & BLOCKED_TOKENS
    assert discover_sql.count(";") == 1

    rows = _discovered()
    assert [(name, reader) for name, reader, _ in rows] == [(name, "sql") for name in TABLES]
    for name, _, sql in rows:
        px_table, columns = TABLES[name]
        # Codes differ between tables, so labels must come from the table being read.
        assert set(re.findall(r"https://[^']+", sql)) == {BASE_URL + px_table}
        # A code missing from the metadata must surface as a NULL label, not a dropped row.
        assert sql.count("LEFT JOIN") == sql.count("JOIN") == len(columns) - 1
        select_list = _normalize(sql).split(" FROM open_data_pxweb_v1_post(")[0].rsplit("SELECT ", 1)[1]
        assert re.findall(r" AS (\w+)", select_list) == columns


def test_nso_mn_housing_cleans_the_published_period_labels() -> None:
    # NSO published August 2026 as '22026-08' in the price table.
    assert _label("apartment_prices_monthly", "month", "22026-08") == "2026-08"
    assert _label("apartment_prices_monthly", "month", "2026-11") == "2026-11"
    # NSO writes quarter 4 as '2021-04', which reads like April.
    assert _label("apartment_prices_quarterly", "quarter", "2021-04") == "2021-Q4"
    assert _label("housing_stock", "indicator", " Living area") == "Living area"
    assert _label("commissioned_dwellings", "year", "2025") == 2025


def test_nso_mn_housing_validation_pairs_match_the_facade() -> None:
    discovered = {name: sql for name, _, sql in _discovered()}
    for table_id, table in _tables().items():
        ref = f"{NAMESPACE}.{table_id}"
        columns = TABLES[table_id][1]
        assert table["ref"] == ref
        assert table["rows_estimate"] > 0
        assert list(table["columns_hint"]) == columns

        (validation,) = table["validations"]
        assert validation["id"] == ref
        assert validation["compare"] == "exact"
        assert validation["order_by"] == columns[:-1]
        direct_sql, odd_sql = validation["direct_sql"], validation["odd_sql"]
        assert f"FROM {ref}\n" in odd_sql
        assert "odd." not in direct_sql
        # The direct control is the facade query plus the filter.
        query = direct_sql[direct_sql.index("WITH meta") : direct_sql.rindex("\nWHERE ")]
        assert _normalize(query) == _normalize(discovered[table_id])
        assert direct_sql[direct_sql.index("ORDER BY") :] == odd_sql[odd_sql.index("ORDER BY") :]


def test_nso_mn_housing_warnings_cover_the_pitfalls() -> None:
    traps = {
        "apartment_prices_monthly": ("million togrogs per m2", "Asking prices", "as one series", "'22026-08'"),
        "apartment_rents_monthly": ("million togrogs per apartment per month", "Asking rents"),
        "apartment_prices_quarterly": ("thousand togrogs per m2", "Closed series", "as one series", "not April"),
        "housing_price_index": ("Always filter reference_period", "ratio with base 1.0"),
        "housing_stock": ("not the living area of the stock", "ODD infers thousand m2"),
        "commissioned_dwellings": ("Always filter indicator and ownership", "ODD infers thousand m2"),
    }
    for table_id, table in _tables().items():
        warnings = "\n".join(table["warnings"])
        for trap in traps[table_id]:
            assert trap in warnings
