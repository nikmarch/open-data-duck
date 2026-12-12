from __future__ import annotations

import json
from pathlib import Path

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SAMPLE_URL = (
    "https://api.fiscaldata.treasury.gov/services/api/fiscal_service/v1/accounting/od/rates_of_exchange"
    "?format=csv&filter=record_date:eq:2026-09-30&sort=src_line_nbr&page%5Bsize%5D=200"
)
SELECTED_COLUMNS = [
    "record_date",
    "country",
    "currency",
    "country_currency_desc",
    "exchange_rate",
    "effective_date",
    "src_line_nbr",
]


def _load_source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == "treasury.fiscaldata.exchange-rates")


def test_treasury_exchange_rates_declares_bounded_csv_facade() -> None:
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
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["license_url"] == "https://fiscaldata.treasury.gov/api-documentation/"
    assert source["release"]["latest"]["method"] == "static-fiscaldata-api-csv-sample"
    assert source["release"]["latest"]["url"] == SAMPLE_URL
    assert source["discovery"]["namespace"] == "odd.treasury_fiscaldata_exchange_rates.latest"
    assert "'read_csv_auto' AS reader" in source["discovery"]["discover_sql"]
    assert f"'{SAMPLE_URL}' AS path" in source["discovery"]["discover_sql"]
    assert table["id"] == "exchange_rates"
    assert table["ref"] == "odd.treasury_fiscaldata_exchange_rates.latest.exchange_rates"
    assert "record date or quarter window" in table["ask_for"]
    assert any("170 rows" in warning for warning in table["warnings"])
    assert any("not daily market" in warning for warning in table["warnings"])
    assert table["columns_hint"]["exchange_rate"].startswith("Foreign currency units per 1 U.S. dollar")
    assert validation["id"] == table["ref"]
    assert validation["compare"] == "exact"
    assert validation["order_by"] == ["src_line_nbr"]
    assert validation["limit"] == 5
    assert "read_csv_auto(" in validation["direct_sql"]
    assert f"'{SAMPLE_URL}'" in validation["direct_sql"]
    assert "compression = 'gzip'" in validation["direct_sql"]
    assert "FROM odd.treasury_fiscaldata_exchange_rates.latest.exchange_rates" in validation["odd_sql"]
    for sql in (validation["direct_sql"], validation["odd_sql"]):
        assert ", ".join(SELECTED_COLUMNS) in sql
        assert "ORDER BY TRY_CAST(src_line_nbr AS INTEGER)" in sql
    for fragment in [
        "treasury reporting rates of exchange",
        "country_currency_desc",
        "exchange_rate",
        "per 1 u.s. dollar",
    ]:
        assert fragment in metadata


def test_treasury_exchange_rates_reader_options_are_valid_json() -> None:
    source = _load_source()
    discover_sql = source["discovery"]["discover_sql"]
    start = discover_sql.index("'{") + 1
    end = discover_sql.index("}'", start) + 1
    options = json.loads(discover_sql[start:end])
    assert options == {"header": True, "all_varchar": True, "compression": "gzip"}


def test_treasury_exchange_rates_columns_hint_cover_selected_columns() -> None:
    source = _load_source()
    columns_hint = source["tables"][0]["columns_hint"]
    for column in SELECTED_COLUMNS:
        assert column in columns_hint
