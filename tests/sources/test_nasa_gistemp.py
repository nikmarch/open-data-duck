from __future__ import annotations

import json
from pathlib import Path

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "nasa.gistemp"
TABLE_REF = "odd.nasa_gistemp.latest.global_monthly_anomalies"
GLB_URL = "https://data.giss.nasa.gov/gistemp/tabledata_v4/GLB.Ts+dSST.csv"
PUBLISHED_COLUMNS = [
    "Year",
    "Jan",
    "Feb",
    "Mar",
    "Apr",
    "May",
    "Jun",
    "Jul",
    "Aug",
    "Sep",
    "Oct",
    "Nov",
    "Dec",
    "J-D",
    "D-N",
    "DJF",
    "MAM",
    "JJA",
    "SON",
]


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def test_nasa_gistemp_declares_global_csv_facade() -> None:
    source = _source()
    table = source["tables"][0]
    validation = table["validations"][0]

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["license_url"] == "https://www.nasa.gov/general/nasa-content-use-policy/"
    assert "GISTEMP Team" in source["attribution"]
    assert "Lenssen" in source["attribution"]
    assert source["release"]["latest"]["url"] == GLB_URL
    assert source["discovery"]["namespace"] == "odd.nasa_gistemp.latest"

    assert table["id"] == "global_monthly_anomalies"
    assert table["ref"] == TABLE_REF
    assert validation["id"] == TABLE_REF
    assert validation["release"] == "latest"
    assert validation["compare"] == "exact"
    assert validation["order_by"] == ["Year"]
    assert validation["limit"] == 5
    assert f"read_csv_auto('{GLB_URL}', skip = 1, all_varchar = true)" in validation["direct_sql"]
    assert f"FROM {TABLE_REF}" in validation["odd_sql"]
    for sql in (validation["direct_sql"], validation["odd_sql"]):
        assert 'SELECT Year, Jan, Jul, "J-D"' in sql
        assert "ORDER BY Year DESC" in sql
        assert "LIMIT 5" in sql


def test_nasa_gistemp_discovery_skips_title_row_and_reads_text() -> None:
    """GLB.Ts+dSST.csv has a one-line title above the header and publishes
    `***` for not-yet-available cells, so the facade must bind `skip = 1` and
    `all_varchar = true` exactly like the direct control SQL."""
    source = _source()
    discover_sql = source["discovery"]["discover_sql"]

    assert "'global_monthly_anomalies' AS name" in discover_sql
    assert "'read_csv_auto' AS reader" in discover_sql
    assert f"'{GLB_URL}' AS path" in discover_sql

    sql_literal = "'{\"skip\":1,\"all_varchar\":true}' AS reader_options"
    assert sql_literal in discover_sql
    assert json.loads('{"skip":1,"all_varchar":true}') == {"skip": 1, "all_varchar": True}


def test_nasa_gistemp_columns_hint_matches_published_header() -> None:
    """The source-contract canary compares columns_hint keys against the live
    schema, so the hints must be exactly the 19 published GISTEMP columns,
    including the hyphenated J-D / D-N names."""
    source = _source()
    table = source["tables"][0]
    hints = table["columns_hint"]

    assert list(hints) == PUBLISHED_COLUMNS
    assert all(isinstance(key, str) for key in hints)
    assert '"J-D"' in hints["J-D"]
    assert "***" in hints["J-D"]

    ask_for = "\n".join(table["ask_for"]).casefold()
    assert "unpivot" in ask_for
    assert "hemisphere" in ask_for

    warnings = "\n".join(table["warnings"]).casefold()
    assert "all_varchar" in warnings
    assert "***" in warnings
    assert "skip = 1" in warnings
    assert "1951-1980" in warnings
    assert "not reproducible" in warnings
    assert "double quotes" in warnings
