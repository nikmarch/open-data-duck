from __future__ import annotations

from pathlib import Path

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "treasury.fiscaldata.monthly-treasury-statement"
TABLE_REF = "odd.treasury_fiscaldata_monthly_treasury_statement.latest.receipts_outlays_summary"
API_URL = (
    "https://api.fiscaldata.treasury.gov/services/api/fiscal_service/v1/accounting/mts/mts_table_1"
    "?format=csv&filter=record_date:eq:2026-11-30&sort=src_line_nbr&page%5Bsize%5D=100"
)


def test_treasury_monthly_treasury_statement_declares_bounded_csv_facade() -> None:
    registry = load_registry(REGISTRY_PATH)
    source = next(source for source in registry["sources"] if source["id"] == SOURCE_ID)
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
    assert source["release"]["latest"]["url"] == API_URL
    assert source["discovery"]["namespace"] == "odd.treasury_fiscaldata_monthly_treasury_statement.latest"
    assert "'receipts_outlays_summary' AS name" in source["discovery"]["discover_sql"]
    assert "'read_csv_auto' AS reader" in source["discovery"]["discover_sql"]
    assert API_URL in source["discovery"]["discover_sql"]
    assert '"all_varchar":true' in source["discovery"]["discover_sql"]
    assert '"compression":"gzip"' in source["discovery"]["discover_sql"]
    assert len(source["tables"]) == 1
    assert table["id"] == "receipts_outlays_summary"
    assert table["ref"] == TABLE_REF
    assert "statement month (record_date)" in table["ask_for"]
    assert any("18 rows" in warning for warning in table["warnings"])
    assert any("record_date=2026-11-30" in warning for warning in table["warnings"])
    assert any("double counting" in warning for warning in table["warnings"])
    for column in [
        "record_date",
        "classification_desc",
        "current_month_gross_rcpt_amt",
        "current_month_gross_outly_amt",
        "current_month_dfct_sur_amt",
        "src_line_nbr",
        "record_fiscal_year",
        "data_type_cd",
        "record_type_cd",
        "sequence_level_nbr",
    ]:
        assert column in table["columns_hint"]
    assert validation["id"] == TABLE_REF
    assert validation["compare"] == "exact"
    assert validation["order_by"] == ["src_line_nbr"]
    assert validation["limit"] == 5
    assert f"read_csv_auto(\n  '{API_URL}'" in validation["direct_sql"]
    assert "compression = 'gzip'" in validation["direct_sql"]
    assert "all_varchar = true" in validation["direct_sql"]
    assert f"FROM {TABLE_REF}" in validation["odd_sql"]
    for sql in (validation["direct_sql"], validation["odd_sql"]):
        assert "ORDER BY TRY_CAST(src_line_nbr AS INTEGER)" in sql
        assert "LIMIT 5" in sql
    for fragment in [
        "monthly treasury statement",
        "receipts, outlays, and the deficit/surplus",
        "classification_desc",
        "current_month_dfct_sur_amt",
        "gzip",
        "do not imply treasury endorsement",
    ]:
        assert fragment in metadata
