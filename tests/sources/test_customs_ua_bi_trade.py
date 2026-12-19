from __future__ import annotations

import re
from pathlib import Path

import duckdb

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "customs_ua.bi_trade"
NAMESPACE = "odd.customs_ua.x2026x09"
REF = f"{NAMESPACE}.monthly_trade"
FILE_URL = (
    "https://data.gov.ua/dataset/c125270a-f24e-4fb3-80cb-ed8e641eb61e/resource/"
    "274d7741-862c-4389-ace6-b6c5d45c1100/download/bi_trade_2026-09_en-csv.gz"
)
COLUMNS = [
    "year", "month", "quarter", "partner", "partner_iso2", "region", "origin", "origin_iso2", "customs_office",
    "hs2", "hs4", "hs6", "hs8", "hs10",
    "turnover_usd", "turnover_uah", "import_usd", "import_uah", "export_usd", "export_uah", "balance_usd", "balance_uah",
    "netto_kg", "taxed_import_usd", "taxed_import_uah", "taxed_import_kg", "import_payments_usd", "import_payments_uah",
    "duty_usd", "duty_uah", "excise_duty_usd", "excise_duty_uah", "vat_usd", "vat_uah", "tax_burden",
    "import_payments_per_kilo_usd", "import_payments_per_kilo_uah", "import_payments_per_unit_usd",
    "import_payments_per_unit_uah", "min_customs_value_per_unit_usd", "min_customs_value_per_unit_uah",
    "avg_customs_value_per_unit_usd", "avg_customs_value_per_unit_uah", "max_customs_value_per_unit_usd",
    "max_customs_value_per_unit_uah",
]
# Raw upstream header after read_csv(normalize_names = true); the reserved words
# Year/Month/Quarter get a leading underscore.
RAW_COLUMNS = [
    "_year", "_month", "state", "region", "state_of_origin", "customs",
    "hs_code_2", "hs_code_4", "hs_code_6", "hs_code_8", "hs_code_10",
    "trade_turnover_usd", "trade_turnover_uah", "import_usd", "import_uah", "export_usd", "export_uah",
    "balance_usd", "balance_uah", "netto_kg", "taxed_import_usd", "taxed_import_uah", "taxed_import_kg",
    "import_payments_usd", "import_payments_uah", "duty_usd", "duty_uah", "excise_duty_usd", "excise_duty_uah",
    "vat_usd", "vat_uah", "tax_burden", "import_payments_per_kilo_usd", "import_payments_per_kilo_uah",
    "import_payments_per_unit_usd", "import_payments_per_unit_uah", "min_customs_value_per_unit_usd",
    "min_customs_value_per_unit_uah", "avg_customs_value_per_unit_usd", "avg_customs_value_per_unit_uah",
    "max_customs_value_per_unit_usd", "max_customs_value_per_unit_uah", "_quarter",
]
BLOCKED_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
}


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _table() -> dict:
    (table,) = _source()["tables"]
    return table


def _discovery_row() -> tuple:
    discover_sql = _source()["discovery"]["discover_sql"]
    (row,) = duckdb.connect().execute(discover_sql.rstrip().rstrip(";")).fetchall()
    return row


def test_customs_ua_is_a_cc_by_ckan_csv_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "ckan"
    assert source["authority"].startswith("State Customs Service of Ukraine")
    assert source["license_url"] == "https://creativecommons.org/licenses/by/4.0/"
    assert source["attribution"].startswith("Source: State Customs Service of Ukraine")
    assert "CC BY 4.0" in source["attribution"]
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["release"]["latest"] == {
        "method": "static-url",
        "url": FILE_URL,
        "source_release": "2026-09",
    }
    assert source["discovery"]["namespace"] == NAMESPACE
    assert _table()["id"] == "monthly_trade"


def test_customs_ua_discovery_is_safe_source_controlled_sql() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]

    # Native ValidateSourceControlledSql splits on every non-alphanumeric char;
    # the renamed import_usd/export_usd columns must never yield a bare
    # "import"/"export" token (they stay joined by the underscore).
    assert not set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower())) & BLOCKED_TOKENS
    assert discover_sql.count(";") == 1

    name, reader, path = _discovery_row()
    assert name == "monthly_trade"
    assert reader == "sql"
    assert ";" not in path
    assert not set(re.findall(r"[A-Za-z0-9_]+", path.lower())) & BLOCKED_TOKENS
    # Plain CSV despite the .gz name, 'nan' nulls, HS codes pinned to BIGINT.
    assert (
        f"FROM read_csv('{FILE_URL}', header = true, compression = 'none', nullstr = 'nan', "
        "normalize_names = true, types = {'hs_code_2': 'BIGINT', 'hs_code_4': 'BIGINT', "
        "'hs_code_6': 'BIGINT', 'hs_code_8': 'BIGINT', 'hs_code_10': 'BIGINT'})"
    ) in path
    assert "lpad(CAST(hs_code_10 AS VARCHAR), 10, '0') AS hs10" in path
    assert "replace(customs, chr(10), ' ') AS customs_office" in path


def test_customs_ua_facade_pads_hs_codes_and_parses_iso2() -> None:
    _, _, path = _discovery_row()
    # Swap the remote read_csv (always the last clause) for raw sample rows:
    # a fruit import (chapter 08, leading zero lost upstream), an export row
    # and a null-partner row with a line break inside the customs office.
    values = [
        (2026, 9, "PL Poland", "EU", "TR Turkey", "Lviv Customs Office", 8, 811, 811_90, 811_907_5, 811_907_500,
         1000.0, 41000.0, 1000.0, 41000.0, 0.0, 0.0, -1000.0, -41000.0, 500.0, 1000.0, 41000.0, 500.0,
         300.0, 12300.0, 100.0, 4100.0, 0.0, 0.0, 200.0, 8200.0, 0.3, 0.6, 24.6, 0.0, 0.0,
         0.0, 0.0, 0.0, 0.0, 0.0, 0.0, "III"),
        (2026, 9, "CN China", "Asia", "UA Ukraine", "Odesa Customs Office", 10, 1001, 100_199, 100_199_00, 1_001_990_000,
         2000.0, 82000.0, 0.0, 0.0, 2000.0, 82000.0, 2000.0, 82000.0, 9000.0, 0.0, 0.0, 0.0,
         0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0,
         0.0, 0.0, 0.0, 0.0, 0.0, 0.0, "III"),
        (2026, 9, None, None, "  Unspecified", "Kropyvnytskyi\nCustoms Office", 87, 8703, 870_323, 870_323_90, 8_703_239_019,
         0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 1500.0, 0.0, 0.0, 0.0,
         0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0,
         0.0, 0.0, 0.0, 0.0, 0.0, 0.0, "III"),
    ]
    assert all(len(row) == len(RAW_COLUMNS) for row in values)

    def literal(value: object) -> str:
        if value is None:
            return "NULL"
        if isinstance(value, str):
            # Keep the embedded line break a real newline, as in the upstream CSV.
            return " || chr(10) || ".join(f"'{part}'" for part in value.split("\n"))
        return str(value)

    sample = "(VALUES " + ", ".join(
        "(" + ", ".join(literal(v) for v in row) + ")" for row in values
    ) + f") AS t({', '.join(RAW_COLUMNS)})"
    local_sql = path[: path.index("FROM read_csv(")] + "FROM " + sample
    relation = duckdb.connect().sql(local_sql)

    assert relation.columns == COLUMNS
    rows = relation.fetchall()
    by_name = [dict(zip(COLUMNS, row)) for row in rows]
    assert [r["hs2"] for r in by_name] == ["08", "10", "87"]
    assert [r["hs4"] for r in by_name] == ["0811", "1001", "8703"]
    assert [r["hs10"] for r in by_name] == ["0811907500", "1001990000", "8703239019"]
    assert [r["partner_iso2"] for r in by_name] == ["PL", "CN", None]
    assert [r["origin_iso2"] for r in by_name] == ["TR", "UA", None]
    assert [r["customs_office"] for r in by_name] == [
        "Lviv Customs Office", "Odesa Customs Office", "Kropyvnytskyi Customs Office",
    ]
    assert by_name[0]["import_usd"] == 1000.0 and by_name[0]["vat_usd"] == 200.0
    assert by_name[1]["export_usd"] == 2000.0 and by_name[1]["quarter"] == "III"
    assert by_name[2]["partner"] is None and by_name[2]["netto_kg"] == 1500.0


def test_customs_ua_table_has_matching_validation_pair() -> None:
    table = _table()
    _, _, path = _discovery_row()

    assert table["ref"] == REF
    assert list(table["columns_hint"])[:14] == COLUMNS[:14]
    assert set(table["columns_hint"]) <= set(COLUMNS)
    assert table["rows_basis"] == "full"
    assert table["rows_estimate"] == 160461

    (validation,) = table["validations"]
    assert validation["id"] == REF
    assert validation["release"] == "x2026x09"
    assert validation["source_release"] == "2026-09"
    assert validation["compare"] == "exact"
    assert validation["limit"] == 5

    direct_sql = validation["direct_sql"]
    odd_sql = validation["odd_sql"]
    assert "INSTALL httpfs; LOAD httpfs;" in direct_sql
    assert "httpfs" not in odd_sql
    assert f"FROM {REF}\n" in odd_sql
    # The control query wraps exactly the facade SQL.
    assert f"FROM ({path})\n" in direct_sql

    def select_and_tail(sql: str) -> str:
        start = sql.index("\nSELECT ")
        select = sql[start : sql.index("\n", start + 1)]
        match = re.search(r"\n(WHERE|GROUP BY) ", sql)
        assert match is not None
        return select + sql[match.start() :]

    assert select_and_tail(direct_sql) == select_and_tail(odd_sql)
    assert "hs4 = '8507'" in odd_sql


def test_customs_ua_warnings_cover_customs_pitfalls() -> None:
    warnings = "\n".join(_table()["warnings"])
    assert "compression = 'none'" in warnings
    assert "zero-pads" in warnings
    assert "both an import and an export value" in warnings
    assert "cepii.baci" in warnings
    assert "NULL partner" in warnings
    assert "2023-05" in warnings
    assert "re-upload" in warnings
    ask_for = "\n".join(_table()["ask_for"])
    assert "partner_iso2" in ask_for
    assert "hs10" in ask_for
