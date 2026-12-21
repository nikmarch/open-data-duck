from __future__ import annotations

import re
from pathlib import Path

import duckdb

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "rvd_hk.property_market"
NAMESPACE = "odd.rvd_hk.latest"
BASE_URL = "https://www.rvd.gov.hk/datagovhk/"
FLAGS = ["remarks", "provisional", "few_transactions"]
TABLES = {
    "domestic_avg_prices": ("1.2M.csv", ["period_month", "class", "region", "avg_price_hkd_per_m2", *FLAGS]),
    "domestic_avg_rents": ("1.1M.csv", ["period_month", "class", "region", "avg_rent_hkd_per_m2_month", *FLAGS]),
    "domestic_price_index": ("1.4M.csv", ["period_month", "class", "price_index", *FLAGS]),
    "domestic_rental_index": ("1.3M.csv", ["period_month", "class", "rental_index", *FLAGS]),
    "domestic_price_index_quarterly": ("1.4Q.csv", ["period_quarter", "class", "price_index", *FLAGS]),
    "domestic_rental_index_quarterly": ("1.3Q.csv", ["period_quarter", "class", "rental_index", *FLAGS]),
    "domestic_sales": (
        "7.3.csv",
        [
            "period_month",
            "primary_sales",
            "primary_consideration_hkd_million",
            "secondary_sales",
            "secondary_consideration_hkd_million",
        ],
    ),
}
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


def _discovery_rows() -> dict[str, tuple]:
    discover_sql = _source()["discovery"]["discover_sql"]
    rows = duckdb.connect().execute(discover_sql.rstrip().rstrip(";")).fetchall()
    return {row[0]: row for row in rows}


def _after_from(sql: str) -> str:
    match = re.search(r"\nWHERE ", sql)
    assert match is not None
    return sql[match.start() :]


def test_rvd_hk_is_a_keyless_csv_source_under_data_gov_hk_terms() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["authority"].startswith("Rating and Valuation Department (RVD)")
    assert source["license_url"] == "https://data.gov.hk/en/terms-and-conditions"
    assert "DATA.GOV.HK" in source["attribution"]
    assert "owns the intellectual property rights" in source["attribution"]
    assert "Changes: ODD unpivots" in source["attribution"]
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["discovery"]["namespace"] == NAMESPACE
    assert list(_tables()) == list(TABLES)
    assert source["release"]["latest"]["method"] == "static-monthly-regenerated-csv"


def test_rvd_hk_discovery_sql_is_safe_and_reads_each_csv() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]
    # Native ValidateSourceControlledSql rejects semicolons and blocked tokens in
    # both the discovery SQL and the per-table reader SQL it emits.
    assert discover_sql.count(";") == 1
    assert not set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower())) & BLOCKED_TOKENS

    rows = _discovery_rows()
    assert list(rows) == list(TABLES)
    for table_id, (name, reader, path, layer, options) in rows.items():
        file_name, columns = TABLES[table_id]
        assert reader == "sql" and layer is None and options is None
        assert ";" not in path
        assert not set(re.findall(r"[A-Za-z0-9_]+", path.lower())) & BLOCKED_TOKENS
        assert f"read_csv('{BASE_URL}{file_name}', skip = 1, header = true, all_varchar = true)" in path
        select_list = path[: re.search(r"\n\s*FROM ", path).start()]
        assert re.findall(r" AS ([a-z_0-9]+),?\n", select_list + "\n") == columns


def test_rvd_hk_wide_tables_unpivot_value_and_remark_pairs() -> None:
    rows = _discovery_rows()
    for table_id, (file_name, columns) in TABLES.items():
        path = rows[table_id][2]
        if table_id == "domestic_sales":
            assert "UNPIVOT" not in path
            continue
        period_col = "Quarter" if columns[0] == "period_quarter" else "Month"
        assert f"ON COLUMNS(* EXCLUDE ({period_col})) INTO NAME col VALUE val" in path
        assert "replace(col, ' - Remarks', '') AS series" in path
        assert "coalesce(contains(max(val) FILTER (WHERE is_remark), 'P'), false) AS provisional" in path
        assert "coalesce(contains(max(val) FILTER (WHERE is_remark), 'Z'), false) AS few_transactions" in path
        assert path.rstrip().endswith("GROUP BY ALL")


def test_rvd_hk_reader_sql_runs_on_a_local_sample(tmp_path: Path) -> None:
    """Execute each reader SQL against a tiny local copy of the upstream layout."""
    samples = {
        "1.2M.csv": (
            "PRIVATE  DOMESTIC  -  AVERAGE  PRICES  BY  CLASS [MONTHLY],,,,,\n"
            "Month,Class A Hong Kong,Class A Hong Kong - Remarks,Class E Kowloon,Class E Kowloon - Remarks\n"
            "12-2025,136878,,-,\n"
            "10-2026,144874,P,219525,PZ\n"
        ),
        "1.4Q.csv": (
            "PRIVATE  DOMESTIC  -  PRICE  INDICES  BY  CLASS  ( TERRITORY-WIDE ) [QUARTERLY],,,,,,,\n"
            'Quarter,Class A,Class A - Remarks,"Classes A, B & C","Classes A, B & C - Remarks",All Classes,All Classes - Remarks\n'
            "10-12/1979,17.2,,-,,16.5,Z\n"
        ),
        "7.3.csv": (
            "DOMESTIC  PRIMARY  AND  SECONDARY  SALES,,,,\n"
            "Month,Primary Sales Number,Primary Sales Consideration,Secondary Sales Number,Secondary Sales Consideration\n"
            "12-2025,1739,20098,4144,31129\n"
        ),
    }
    for name, text in samples.items():
        (tmp_path / name).write_text(text)
    rows = _discovery_rows()
    con = duckdb.connect()

    def run(table_id: str, file_name: str) -> list[tuple]:
        sql = rows[table_id][2].replace(BASE_URL + file_name, str(tmp_path / file_name))
        return con.execute(f"SELECT * FROM ({sql}) ORDER BY ALL").fetchall()

    prices = run("domestic_avg_prices", "1.2M.csv")
    assert [(str(r[0]), *r[1:]) for r in prices] == [
        ("2025-12-01", "A", "Hong Kong", 136878, None, False, False),
        ("2025-12-01", "E", "Kowloon", None, None, False, False),
        ("2026-10-01", "A", "Hong Kong", 144874, "P", True, False),
        ("2026-10-01", "E", "Kowloon", 219525, "PZ", True, True),
    ]
    quarterly = run("domestic_price_index_quarterly", "1.4Q.csv")
    assert [(str(r[0]), *r[1:]) for r in quarterly] == [
        ("1979-10-01", "A", 17.2, None, False, False),
        ("1979-10-01", "A, B & C", None, None, False, False),
        ("1979-10-01", "All", 16.5, "Z", False, True),
    ]
    sales = run("domestic_sales", "7.3.csv")
    assert [(str(r[0]), *r[1:]) for r in sales] == [("2025-12-01", 1739, 20098, 4144, 31129)]


def test_rvd_hk_tables_have_matching_validation_pairs() -> None:
    for table_id, table in _tables().items():
        file_name, columns = TABLES[table_id]
        assert table["ref"] == f"{NAMESPACE}.{table_id}"
        assert table["rows_basis"] == "full"
        assert list(table["columns_hint"]) == columns
        (validation,) = table["validations"]
        assert validation["id"] == f"{NAMESPACE}.{table_id}"
        assert validation["release"] == "latest"
        assert validation["source_release_floats"] is True
        assert validation["compare"] == "exact"
        direct_sql, odd_sql = validation["direct_sql"], validation["odd_sql"]
        assert f"FROM odd.rvd_hk.latest.{table_id}\n" in odd_sql
        assert "read_" not in odd_sql
        assert f"read_csv('{BASE_URL}{file_name}', skip = 1, header = true, all_varchar = true)" in direct_sql
        assert _after_from(direct_sql) == _after_from(odd_sql)
        direct_select = direct_sql[direct_sql.index("SELECT ") : direct_sql.index("\nFROM ")]
        direct_aliases = re.findall(r" AS ([a-z_0-9]+),?\n", direct_select + "\n")
        odd_select = odd_sql[odd_sql.index("SELECT ") : odd_sql.index("\nFROM ")]
        assert odd_select == "SELECT " + ", ".join(direct_aliases)
        # Validations pin months that are already final (no P flag).
        assert "2026-" not in _after_from(odd_sql)


def test_rvd_hk_hints_and_warnings_cover_flags_units_and_classes() -> None:
    for table_id, table in _tables().items():
        warnings = "\n".join(table["warnings"])
        assert "overwritten in place" in warnings
        assert "DATA.GOV.HK Terms and Conditions" in warnings
        if table_id == "domestic_sales":
            assert "HK$ million" in warnings
            continue
        hints = table["columns_hint"]
        assert "fewer than 20 transactions" in hints["remarks"]
        assert "provisional" in hints["remarks"]
        assert "< 40 m2" in hints["class"]
        assert "Public housing" in warnings
        assert "hdb.resale_flat_prices" in warnings
        assert "text max() returns 12-2025" in warnings
    assert "per m2 of saleable area" in _tables()["domestic_avg_prices"]["columns_hint"]["avg_price_hkd_per_m2"]
    assert "1999 = 100" in _tables()["domestic_price_index"]["columns_hint"]["price_index"]
    assert "Primary sales" in "\n".join(_tables()["domestic_avg_prices"]["warnings"])
