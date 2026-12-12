from __future__ import annotations

import json
from pathlib import Path

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SAMPLE_URL = "https://data-api.ecb.europa.eu/service/data/EXR/D..EUR.SP00.A?format=csvdata&lastNObservations=1"
SELECTED_COLUMNS = [
    "KEY",
    "CURRENCY",
    "CURRENCY_DENOM",
    "TIME_PERIOD",
    "OBS_VALUE",
    "OBS_STATUS",
]


def _load_source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == "ecb.exr.exchange-rates")


def test_ecb_exchange_rates_declares_bounded_csv_facade() -> None:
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
    assert source["license_url"].startswith("https://www.ecb.europa.eu/stats/ecb_statistics/governance_and_quality_framework/")
    assert "Source: ECB statistics" in source["attribution"]
    assert source["release"]["latest"]["method"] == "static-sdmx-csvdata-api-sample"
    assert source["release"]["latest"]["url"] == SAMPLE_URL
    assert source["discovery"]["namespace"] == "odd.ecb_exr.latest"
    assert "'read_csv_auto' AS reader" in source["discovery"]["discover_sql"]
    assert f"'{SAMPLE_URL}' AS path" in source["discovery"]["discover_sql"]
    assert table["id"] == "exchange_rates"
    assert table["ref"] == "odd.ecb_exr.latest.exchange_rates"
    assert "currency ISO codes" in table["ask_for"]
    assert any("44 rows" in warning for warning in table["warnings"])
    assert any("not transaction rates" in warning for warning in table["warnings"])
    assert any("discontinued currencies" in warning for warning in table["warnings"])
    assert any("lastNObservations" in warning for warning in table["warnings"])
    assert table["columns_hint"]["OBS_VALUE"].startswith("Reference rate as CURRENCY units per 1 EUR")
    assert validation["id"] == table["ref"]
    assert validation["compare"] == "exact"
    assert validation["order_by"] == ["CURRENCY", "TIME_PERIOD"]
    assert validation["limit"] == 5
    assert "read_csv_auto(" in validation["direct_sql"]
    assert f"'{SAMPLE_URL}'" in validation["direct_sql"]
    assert "FROM odd.ecb_exr.latest.exchange_rates" in validation["odd_sql"]
    for sql in (validation["direct_sql"], validation["odd_sql"]):
        assert ", ".join(SELECTED_COLUMNS) in sql
        assert "ORDER BY CURRENCY, TIME_PERIOD" in sql
    for fragment in [
        "european central bank",
        "reference rate",
        "per 1 eur",
        "format=csvdata",
        "lastnobservations=1",
    ]:
        assert fragment in metadata


def test_ecb_exchange_rates_reader_options_are_valid_json() -> None:
    source = _load_source()
    discover_sql = source["discovery"]["discover_sql"]
    start = discover_sql.index("'{") + 1
    end = discover_sql.index("}'", start) + 1
    options = json.loads(discover_sql[start:end])
    assert options == {"header": True}


def test_ecb_exchange_rates_columns_hint_cover_selected_columns() -> None:
    source = _load_source()
    columns_hint = source["tables"][0]["columns_hint"]
    for column in SELECTED_COLUMNS:
        assert column in columns_hint
