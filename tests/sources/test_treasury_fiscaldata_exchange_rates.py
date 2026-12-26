from __future__ import annotations

from pathlib import Path

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "treasury.fiscaldata.exchange-rates"
TABLE_REF = "odd.treasury_fiscaldata_exchange_rates.latest.exchange_rates"
DATASET_URL = "https://api.fiscaldata.treasury.gov/services/api/fiscal_service/v1/accounting/od/rates_of_exchange"
API_TEMPLATE = f"{DATASET_URL}?format=csv&filter={{where}}&sort=record_date,src_line_nbr"
DIRECT_SAMPLE_URL = f"{DATASET_URL}?format=csv&filter=record_date:eq:2026-09-30&sort=src_line_nbr&page%5Bsize%5D=200"
SELECTED_COLUMNS = [
    "record_date",
    "country",
    "currency",
    "country_currency_desc",
    "exchange_rate",
    "effective_date",
    "src_line_nbr",
]
PUSHED_COLUMNS = ["record_date", "country", "currency", "country_currency_desc", "src_line_nbr"]


def _load_source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def test_treasury_exchange_rates_declares_fiscaldata_api_facade() -> None:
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
    assert source["release"]["latest"]["method"] == "fiscaldata-api"
    assert source["release"]["latest"]["url"] == DATASET_URL
    assert source["discovery"]["namespace"] == "odd.treasury_fiscaldata_exchange_rates.latest"
    assert "'open_data_api_query' AS reader" in source["discovery"]["discover_sql"]
    assert f"'{API_TEMPLATE}' AS path" in source["discovery"]["discover_sql"]
    assert len(source["tables"]) == 1
    assert table["id"] == "exchange_rates"
    assert table["ref"] == TABLE_REF
    assert table["rows_basis"] == "upstream-reported"
    assert table["rows_estimate"] > 19_000
    assert "record date or quarter window" in table["ask_for"]
    assert any("172 rows" in warning for warning in table["warnings"])
    assert any("not daily market" in warning for warning in table["warnings"])
    assert any("case-sensitive upstream" in warning for warning in table["warnings"])
    assert table["columns_hint"]["exchange_rate"].startswith("Foreign currency units per 1 U.S. dollar")
    for fragment in [
        "treasury reporting rates of exchange",
        "country_currency_desc",
        "exchange_rate",
        "per 1 u.s. dollar",
        "filter=",
        "page[size]",
    ]:
        assert fragment in metadata


def test_treasury_exchange_rates_api_block_pushes_record_date_and_names() -> None:
    table = _load_source()["tables"][0]
    api = table["api"]

    assert api["dialect"] == "fiscaldata"
    assert api["path"] == API_TEMPLATE
    assert "page%5B" not in api["path"] and "page[" not in api["path"]
    assert list(api["filters"]) == PUSHED_COLUMNS
    assert api["filters"]["record_date"] == {"type": "date"}
    assert api["filters"]["src_line_nbr"] == {"type": "integer"}
    for column in ("country", "currency", "country_currency_desc"):
        assert api["filters"][column] == {"type": "text"}
    assert not any(spec.get("required") for spec in api["filters"].values()), "the dataset is small enough for a full read"
    assert list(api["columns"]) == list(table["columns_hint"])
    assert api["columns"]["record_date"] == "DATE"
    assert api["columns"]["effective_date"] == "DATE"
    assert api["columns"]["src_line_nbr"] == "BIGINT"
    assert api["columns"]["exchange_rate"] == "VARCHAR"
    assert table["pushed_filter"] == {
        "wide": "record_date >= DATE '2026-01-01' AND record_date <= DATE '2026-09-30'",
        "narrow": "record_date = DATE '2026-09-30'",
    }
    pushed_warning = next(warning for warning in table["warnings"] if warning.startswith("Filters sent to the API"))
    for column in PUSHED_COLUMNS:
        assert column in pushed_warning
    assert "IS [NOT] NULL" in pushed_warning


def test_treasury_exchange_rates_validation_pair_moves_the_old_sample_filter_into_where() -> None:
    table = _load_source()["tables"][0]
    validation = table["validations"][0]

    assert validation["id"] == TABLE_REF
    assert validation["compare"] == "exact"
    assert validation["order_by"] == ["src_line_nbr"]
    assert validation["limit"] == 5
    assert "read_csv(" in validation["direct_sql"]
    assert f"'{DIRECT_SAMPLE_URL}'" in validation["direct_sql"]
    assert "compression = 'gzip'" in validation["direct_sql"]
    assert f"FROM {TABLE_REF}" in validation["odd_sql"]
    assert "WHERE record_date = DATE '2026-09-30'" in validation["odd_sql"]
    assert "ORDER BY src_line_nbr" in validation["odd_sql"]
    for sql in (validation["direct_sql"], validation["odd_sql"]):
        assert ", ".join(SELECTED_COLUMNS) in sql


def test_treasury_exchange_rates_columns_hint_cover_selected_columns() -> None:
    source = _load_source()
    columns_hint = source["tables"][0]["columns_hint"]
    for column in SELECTED_COLUMNS:
        assert column in columns_hint
