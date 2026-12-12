from __future__ import annotations

from pathlib import Path

import duckdb
import pytest

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "eia.eia930.balance"
TABLE_REF = "odd.eia930.latest.balance_hourly"
PINNED_URL = "https://www.eia.gov/electricity/gridmonitor/sixMonthFiles/EIA930_BALANCE_2025_Jul_Dec.csv"


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def test_eia930_declares_six_month_csv_facade() -> None:
    source = _source()
    table = source["tables"][0]
    validation = table["validations"][0]

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["release"]["latest"]["method"] == "current-date-six-month-csv"
    assert source["release"]["pinned"] == {"duckdb_setting": "eia930_release", "example": "2025_Jul_Dec"}
    assert source["discovery"]["namespace"] == "odd.eia930.latest"

    assert table["id"] == "balance_hourly"
    assert table["ref"] == TABLE_REF
    assert validation["id"] == TABLE_REF
    assert validation["source_release"] == "2025_Jul_Dec"
    assert validation["compare"] == "exact"
    assert validation["order_by"] == ["balancing_authority", "data_date", "hour_number"]
    assert validation["limit"] == 5
    assert f"read_csv_auto('{PINNED_URL}')" in validation["direct_sql"]
    assert f"FROM {TABLE_REF}" in validation["odd_sql"]
    assert "SET VARIABLE eia930_release = '2025_Jul_Dec';" in validation["odd_sql"]


def test_eia930_validation_pair_sets_force_download_on_both_sides() -> None:
    """EIA's IIS server answers range requests with the whole file, which makes
    DuckDB httpfs throw `Server sent back more data than expected`. Both sides
    of the pair must opt into a full download so the comparison is reproducible,
    and the warning must tell users to do the same."""
    source = _source()
    table = source["tables"][0]
    validation = table["validations"][0]

    assert "SET force_download = true;" in validation["direct_sql"]
    assert "SET force_download = true;" in validation["odd_sql"]
    warnings = "\n".join(table["warnings"])
    assert "SET force_download = true;" in warnings
    assert "more data than expected" in warnings


def test_eia930_discovery_substitutes_release_into_file_name() -> None:
    source = _source()
    discover_sql = source["discovery"]["discover_sql"]

    assert "'read_csv_auto' AS reader" in discover_sql
    assert "'https://www.eia.gov/electricity/gridmonitor/sixMonthFiles/EIA930_BALANCE_{release}.csv' AS path" in discover_sql
    assert discover_sql.count("{release}") == 1


@pytest.mark.parametrize(
    ("today", "expected"),
    [
        ("2026-01-01", "2025_Jul_Dec"),  # grace period: the new Jan_Jun file may not exist yet
        ("2026-01-08", "2026_Jan_Jun"),
        ("2026-06-30", "2026_Jan_Jun"),
        ("2026-07-03", "2026_Jan_Jun"),  # grace period again at the July switch
        ("2026-07-08", "2026_Jul_Dec"),
        ("2026-12-12", "2026_Jul_Dec"),
    ],
)
def test_eia930_latest_release_resolves_current_half_year_with_grace_period(today: str, expected: str) -> None:
    """`latest` is derived from the calendar, so pin the clock in the test by
    swapping `current_date` for a literal and executing the same expression."""
    source = _source()
    resolve_sql = source["release"]["latest"]["resolve_sql"]
    assert "current_date" in resolve_sql
    pinned_sql = resolve_sql.replace("current_date", f"DATE '{today}'")

    with duckdb.connect() as connection:
        assert connection.execute(pinned_sql).fetchone() == (expected,)


def test_eia930_columns_hint_uses_published_header_names() -> None:
    """The source-contract canary compares columns_hint keys against the live
    schema, so every hinted column must be a header exactly as EIA publishes it
    (spaces and parentheses included)."""
    source = _source()
    table = source["tables"][0]
    hints = table["columns_hint"]

    for column in [
        "Balancing Authority",
        "Data Date",
        "Hour Number",
        "Local Time at End of Hour",
        "UTC Time at End of Hour",
        "Demand Forecast (MW)",
        "Demand (MW)",
        "Net Generation (MW)",
        "Total Interchange (MW)",
        "Sum(Valid DIBAs) (MW)",
        "Demand (MW) (Adjusted)",
        "Net Generation (MW) from Coal",
        "Net Generation (MW) from Natural Gas",
        "Net Generation (MW) from Nuclear",
        "Net Generation (MW) from Solar without Integrated Battery Storage",
        "Net Generation (MW) from Wind without Integrated Battery Storage",
        "Region",
    ]:
        assert column in hints

    warnings = "\n".join(table["warnings"]).casefold()
    assert "six-month window" in warnings
    assert "set variable eia930_release" in warnings
    assert "hour-ending" in warnings
    assert "19 columns" in warnings
    assert "public domain" in warnings
