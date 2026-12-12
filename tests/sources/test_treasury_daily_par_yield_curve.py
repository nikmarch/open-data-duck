from __future__ import annotations

import json
from pathlib import Path

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "treasury.daily-par-yield-curve"
TABLE_REF = "odd.treasury_yield_curve.latest.par_yield_curve_daily"
ALL_HISTORY_URL = (
    "https://home.treasury.gov/resource-center/data-chart-center/interest-rates/daily-treasury-rates.csv/all/all"
    "?type=daily_treasury_yield_curve&field_tdr_date_value=all&page&_format=csv"
)
EXPECTED_COLUMNS = [
    "Date",
    "1 Mo",
    "1.5 Month",
    "2 Mo",
    "3 Mo",
    "4 Mo",
    "6 Mo",
    "1 Yr",
    "2 Yr",
    "3 Yr",
    "5 Yr",
    "7 Yr",
    "10 Yr",
    "20 Yr",
    "30 Yr",
]
SELECTED_ALIASES = [
    ('"Date" AS rate_date', "rate_date"),
    ('"1 Mo" AS m1', "m1"),
    ('"3 Mo" AS m3', "m3"),
    ('"2 Yr" AS y2', "y2"),
    ('"10 Yr" AS y10', "y10"),
    ('"30 Yr" AS y30', "y30"),
]


def _load_source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def test_treasury_par_yield_curve_declares_all_history_csv_facade() -> None:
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
    assert source["license_url"].startswith("https://home.treasury.gov/")
    assert source["release"]["latest"]["method"] == "static-treasury-all-history-csv"
    assert source["release"]["latest"]["url"] == ALL_HISTORY_URL
    assert source["discovery"]["namespace"] == "odd.treasury_yield_curve.latest"
    assert "'read_csv' AS reader" in source["discovery"]["discover_sql"]
    assert f"'{ALL_HISTORY_URL}' AS path" in source["discovery"]["discover_sql"]
    assert len(source["tables"]) == 1
    assert table["id"] == "par_yield_curve_daily"
    assert table["ref"] == TABLE_REF
    assert any("tenors" in item for item in table["ask_for"])
    assert any("double-quote" in warning for warning in table["warnings"])
    assert any("2021-12-06" in warning for warning in table["warnings"])
    assert any("Smoke sample" in warning and "2024-12-02" in warning for warning in table["warnings"])
    assert validation["id"] == table["ref"]
    assert validation["release"] == "latest"
    assert validation["compare"] == "exact"
    assert validation["order_by"] == ["rate_date"]
    assert validation["limit"] == 5
    assert "read_csv(" in validation["direct_sql"]
    assert f"'{ALL_HISTORY_URL}'" in validation["direct_sql"]
    assert "header = true" in validation["direct_sql"]
    assert f"FROM {TABLE_REF}" in validation["odd_sql"]
    for sql in (validation["direct_sql"], validation["odd_sql"]):
        for projection, _alias in SELECTED_ALIASES:
            assert projection in sql
        assert "WHERE \"Date\" BETWEEN DATE '2024-12-02' AND DATE '2024-12-06'" in sql
        assert "ORDER BY rate_date" in sql
        assert "LIMIT 5" in sql
    for fragment in [
        "par yield curve",
        "constant-maturity",
        "percent",
        "business day",
        "daily_treasury_yield_curve",
    ]:
        assert fragment in metadata


def test_treasury_par_yield_curve_columns_hint_matches_live_header() -> None:
    # The source contract canary compares columns_hint keys against the live schema,
    # so the hint must spell out every tenor column exactly as Treasury publishes it.
    table = _load_source()["tables"][0]
    assert list(table["columns_hint"].keys()) == EXPECTED_COLUMNS
    for column in EXPECTED_COLUMNS:
        assert f'"{column}"' in table["columns_hint"][column]


def test_treasury_par_yield_curve_reader_options_are_valid_json() -> None:
    source = _load_source()
    discover_sql = source["discovery"]["discover_sql"]
    start = discover_sql.index("'{") + 1
    end = discover_sql.index("}'", start) + 1
    options = json.loads(discover_sql[start:end])
    assert options == {"header": True}


def test_treasury_par_yield_curve_metadata_strings_are_not_split_on_commas() -> None:
    table = _load_source()["tables"][0]
    for item in [*table["ask_for"], *table["warnings"]]:
        assert isinstance(item, str)
        assert len(item) > 20
    assert all(isinstance(value, str) for value in table["columns_hint"].values())
