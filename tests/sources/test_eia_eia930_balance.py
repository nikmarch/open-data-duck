from __future__ import annotations

from pathlib import Path

import duckdb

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
    assert source["release"]["latest"]["method"] == "eia-file-list-csv"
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


def test_eia930_validation_pair_downloads_whole_files_without_a_user_set() -> None:
    """EIA's IIS server answers range requests with the whole file, which makes
    DuckDB httpfs throw `Server sent back more data than expected`. Both sides
    of the pair must opt into a full download so the comparison is reproducible,
    and the warning must tell users to do the same."""
    source = _source()
    table = source["tables"][0]
    validation = table["validations"][0]

    assert "INSTALL httpfs;" in validation["direct_sql"]
    assert _source()["discovery"]["force_download"] is True
    assert "SET force_download = true;" in validation["direct_sql"]
    assert "force_download" not in validation["odd_sql"]
    warnings = "\n".join(table["warnings"])
    assert "force_download" not in warnings
    assert "downloads the full" in warnings


def test_eia930_discovery_substitutes_release_into_file_name() -> None:
    source = _source()
    discover_sql = source["discovery"]["discover_sql"]

    assert "'read_csv_auto' AS reader" in discover_sql
    assert "'https://www.eia.gov/electricity/gridmonitor/sixMonthFiles/EIA930_BALANCE_{release}.csv' AS path" in discover_sql
    assert discover_sql.count("{release}") == 1


META_URL = "https://www.eia.gov/electricity/gridmonitor/sixMonthFiles/EIA930_File_List_Meta.csv"
META_FIXTURE = """\
"#SURVEY","FILENAME","CONTENT_FILENAME","DESCRIPTION","YEAR","PERIOD","MONTHS","LAST_UPDATED","LAST_REVISED"
EIA-930 OC,EIA930_BALANCE_2025_Jul_Dec.csv,EIA930_BALANCE_2025_Jul_Dec.csv,BALANCE,2025,2,Jul_Dec,12/11/2026 10:41:39.000000,12/11/2026 10:41:39.000
EIA-930 OC,EIA930_INTERCHANGE_2025_Jul_Dec.csv,EIA930_INTERCHANGE_2025_Jul_Dec.csv,INTERCHANGE,2025,2,Jul_Dec,12/11/2026 10:41:39.000000,12/11/2026 10:41:39.000
EIA-930 OC,EIA930_BALANCE_2026_Jul_Dec.csv,EIA930_BALANCE_2026_Jul_Dec.csv,BALANCE,2026,2,Jul_Dec,12/11/2026 10:41:49.000000,12/11/2026 10:41:49.000
EIA-930 OC,EIA930_BALANCE_2026_Jan_Jun.csv,EIA930_BALANCE_2026_Jan_Jun.csv,BALANCE,2026,1,Jan_Jun,12/11/2026 10:41:44.000000,12/11/2026 10:41:44.000
EIA-930 OC,EIA930_INTERCHANGE_2026_Jul_Dec.csv,EIA930_INTERCHANGE_2026_Jul_Dec.csv,INTERCHANGE,2026,2,Jul_Dec,12/11/2026 10:41:49.000000,12/11/2026 10:41:49.000
"""


def test_eia930_latest_release_is_newest_balance_file_in_eia_manifest(tmp_path: Path) -> None:
    """`latest` comes from EIA's own six-month file manifest, not from the
    calendar, so a new half-year file is picked up only once EIA publishes it.
    Run the registry's resolve_sql against a local copy of the manifest shape;
    the newest file must win on (YEAR, PERIOD), not on string order, and
    INTERCHANGE rows must be ignored."""
    source = _source()
    assert source["release"]["latest"]["url"] == META_URL
    resolve_sql = source["release"]["latest"]["resolve_sql"]
    assert META_URL in resolve_sql
    assert "WHERE DESCRIPTION = 'BALANCE'" in resolve_sql

    fixture = tmp_path / "EIA930_File_List_Meta.csv"
    fixture.write_text(META_FIXTURE, encoding="utf-8")
    local_sql = resolve_sql.replace(META_URL, fixture.as_posix())

    with duckdb.connect() as connection:
        assert connection.execute(local_sql).fetchone() == ("2026_Jul_Dec",)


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
    assert "44 columns" in warnings
    assert "2024_jul_dec onward" in warnings
    assert "public domain" in warnings
