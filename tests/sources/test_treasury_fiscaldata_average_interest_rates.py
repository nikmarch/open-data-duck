from __future__ import annotations

from pathlib import Path

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")


def test_treasury_average_interest_rates_declares_bounded_json_facade() -> None:
    registry = load_registry(REGISTRY_PATH)
    source = next(
        source for source in registry["sources"] if source["id"] == "treasury.fiscaldata.average-interest-rates"
    )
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
    assert source["release"]["latest"]["method"] == "static-fiscaldata-api-json-sample"
    assert source["discovery"]["namespace"] == "odd.treasury_fiscaldata_average_interest_rates.latest"
    assert "'sql' AS reader" in source["discovery"]["discover_sql"]
    assert "read_json(" in source["discovery"]["discover_sql"]
    assert "compression = ''gzip''" in source["discovery"]["discover_sql"]
    assert "record_date:eq:2026-11-30" in source["discovery"]["discover_sql"]
    assert table["id"] == "average_interest_rates"
    assert table["ref"] == "odd.treasury_fiscaldata_average_interest_rates.latest.average_interest_rates"
    assert "record date or date window" in table["ask_for"]
    assert any("row_count=16" in warning for warning in table["warnings"])
    assert table["columns_hint"]["security_desc"].startswith("Specific Treasury security description")
    assert validation["id"] == table["ref"]
    assert "read_json('https://api.fiscaldata.treasury.gov/services/api/fiscal_service/v2/accounting/od/avg_interest_rates" in validation["direct_sql"]
    assert "compression = 'gzip'" in validation["direct_sql"]
    assert "FROM odd.treasury_fiscaldata_average_interest_rates.latest.average_interest_rates" in validation[
        "odd_sql"
    ]
    for fragment in [
        "average interest rates on u.s. treasury securities",
        "security_type_desc",
        "avg_interest_rate_amt",
        "average_rate_sum",
    ]:
        assert fragment in metadata
