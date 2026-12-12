from __future__ import annotations

import json
from pathlib import Path

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SAMPLE_URL = "https://data.api.abs.gov.au/rest/data/ABS,CPI,1.1.0/1.10001.10.50.Q?startPeriod=2024-Q1&format=csvfile"
SELECTED_COLUMNS = [
    "DATAFLOW",
    "MEASURE",
    '"INDEX"',
    "TSEST",
    "REGION",
    "FREQ",
    "TIME_PERIOD",
    "OBS_VALUE",
    "UNIT_MEASURE",
]


def _load_source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == "abs.data-api.cpi")


def test_abs_cpi_declares_bounded_sdmx_csv_facade() -> None:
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
    assert source["license_url"] == "https://www.abs.gov.au/website-privacy-copyright-and-disclaimer"
    assert "CC BY 4.0" in source["attribution"]
    assert source["release"]["latest"]["method"] == "static-sdmx-api-csv-sample"
    assert source["release"]["latest"]["url"] == SAMPLE_URL
    assert source["discovery"]["namespace"] == "odd.abs.latest"
    assert "'read_csv_auto' AS reader" in source["discovery"]["discover_sql"]
    assert f"'{SAMPLE_URL}' AS path" in source["discovery"]["discover_sql"]
    assert table["id"] == "cpi"
    assert table["ref"] == "odd.abs.latest.cpi"
    assert any("CPI_M" in item for item in table["ask_for"])
    assert any("1.0.0" in warning and "404" in warning for warning in table["warnings"])
    assert any("7 rows" in warning for warning in table["warnings"])
    assert table["columns_hint"]["INDEX"].startswith("Expenditure class code; 10001 = All groups CPI")
    assert validation["id"] == table["ref"]
    assert validation["compare"] == "exact"
    assert validation["order_by"] == ["TIME_PERIOD"]
    assert validation["limit"] == 5
    assert "read_csv_auto(" in validation["direct_sql"]
    assert f"'{SAMPLE_URL}'" in validation["direct_sql"]
    assert "FROM odd.abs.latest.cpi" in validation["odd_sql"]
    for sql in (validation["direct_sql"], validation["odd_sql"]):
        assert ", ".join(SELECTED_COLUMNS) in sql
        assert "ORDER BY TIME_PERIOD" in sql
    for fragment in [
        "australian bureau of statistics",
        "consumer price index",
        "all groups cpi",
        "eight capital cities",
        "startperiod",
    ]:
        assert fragment in metadata


def test_abs_cpi_reader_options_are_valid_json() -> None:
    source = _load_source()
    discover_sql = source["discovery"]["discover_sql"]
    start = discover_sql.index("'{") + 1
    end = discover_sql.index("}'", start) + 1
    options = json.loads(discover_sql[start:end])
    assert options == {"header": True}


def test_abs_cpi_columns_hint_cover_selected_columns() -> None:
    source = _load_source()
    columns_hint = source["tables"][0]["columns_hint"]
    for column in SELECTED_COLUMNS:
        assert column.strip('"') in columns_hint
