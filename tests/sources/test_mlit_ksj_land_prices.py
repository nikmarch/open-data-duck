from __future__ import annotations

import json
import re
from pathlib import Path

import duckdb

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "mlit.ksj.land-prices"
NAMESPACE = "odd.mlit.x2026"
TABLE_REF = f"{NAMESPACE}.land_price_points"
ZIP_URL = "https://nlftp.mlit.go.jp/ksj/gml/data/L01/L01-26/L01-26_GML.zip"
ZIP_MEMBER = f"zip://{ZIP_URL}/L01-26_GML/L01-26.geojson"
BLOCKED_SOURCE_SQL_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
}


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _facade_path() -> str:
    [(name, reader, path)] = duckdb.connect().execute(_source()["discovery"]["discover_sql"]).fetchall()
    assert (name, reader) == ("land_price_points", "sql")
    return path


def _feature(serial: str, **overrides: object) -> dict:
    """One site in the upstream layout: '_' for empty text, 0 for years without a price."""
    properties: dict[str, object] = {f"L01_{n:03d}": 0 for n in range(1, 149)}
    properties.update({f"L01_{n:03d}": "_" for n in (26, 35, 40, 41, 43, 44, 45, 46, 49, 51, 52, 55, 56)})
    properties.update(
        L01_001="13101", L01_002="005", L01_003=serial, L01_004="13101", L01_005="005", L01_006=serial,
        L01_007=2026, L01_008=1010, L01_009=1.0, L01_010=1, L01_024="千代田", L01_104=1000, L01_105=1010,
    )
    properties.update(overrides)
    return {
        "type": "Feature",
        "geometry": {"type": "Point", "coordinates": [139.76, 35.68]},
        "properties": properties,
    }


def test_mlit_land_prices_is_a_cc_by_japan_zipfs_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["categories"] == ["property-housing"]
    assert source["geography"] == [{"level": "country", "code": "JP"}]
    assert source["license_url"] == "https://nlftp.mlit.go.jp/ksj/other/agreement.html"
    assert "CC BY 4.0" in source["attribution"]
    assert "国土数値情報（地価公示データ）" in source["attribution"]
    assert source["requirements"] == {
        "duckdb_extensions": ["httpfs", {"name": "zipfs", "repository": "community"}]
    }
    assert source["discovery"]["namespace"] == NAMESPACE
    assert source["release"]["latest"]["url"] == ZIP_URL


def test_mlit_land_prices_discovery_is_safe_source_sql() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]

    # The native validator rejects semicolons and blocked words even inside string literals.
    assert discover_sql.count(";") == 1
    assert discover_sql.rstrip().endswith(";")
    assert not set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower())) & BLOCKED_SOURCE_SQL_TOKENS

    path = _facade_path()
    assert f"'{ZIP_MEMBER}'" in path
    # With the default format read_json returns zero rows for this file, without an error.
    assert "format = 'unstructured'" in path


def test_mlit_land_prices_facade_maps_a_local_geojson(tmp_path: Path) -> None:
    geojson = tmp_path / "L01-26.geojson"
    features = [
        _feature("001", L01_026="丸の内２－２－１", L01_032=1, L01_057=80, L01_062=500),
        _feature("002", L01_004="00000", L01_005="000", L01_006="000", L01_009=0.0, L01_010=4, L01_104=0),
        _feature("003", L01_008=1000, L01_009=0.0, L01_105=1000),
    ]
    geojson.write_text(
        json.dumps({"type": "FeatureCollection", "name": "L01-26", "features": features}, ensure_ascii=False, indent=1),
        encoding="utf-8",
    )
    con = duckdb.connect()
    con.execute(f"CREATE TABLE sites AS {_facade_path().replace(ZIP_MEMBER, geojson.as_posix())}")

    columns = {row[0]: row[1] for row in con.execute("DESCRIBE sites").fetchall()}
    [table] = _source()["tables"]
    hints = table["columns_hint"]
    assert list(columns) == list(hints)
    assert {name: hint.split(" ", 1)[0] for name, hint in hints.items()} == columns

    rows = con.execute(
        "SELECT serial_no, previous_serial_no, price_jpy_per_m2, yoy_change_pct, price_1983_jpy_per_m2, "
        "price_2025_jpy_per_m2, price_2026_jpy_per_m2, residential_address, has_gas, building_coverage_pct, "
        "longitude, latitude FROM sites ORDER BY serial_no"
    ).fetchall()
    # A new site has no yearly change (NULL); a continuing site with an unchanged price keeps 0.0.
    assert rows == [
        ("001", "001", 1010, 1.0, 500, 1000, 1010, "丸の内２－２－１", True, 80, 139.76, 35.68),
        ("002", None, 1010, None, None, None, 1010, None, False, None, 139.76, 35.68),
        ("003", "003", 1000, 0.0, None, 1000, 1000, None, False, None, 139.76, 35.68),
    ]


def test_mlit_land_prices_year_columns_follow_the_2026_layout() -> None:
    path = _facade_path()
    # L01_062 is 1983 and L01_105 is 2026: the field number plus 1921 is the year.
    for year in range(1983, 2027):
        assert f"nullif(p.L01_{year - 1921:03d}, 0) AS price_{year}_jpy_per_m2" in path


def test_mlit_land_prices_validation_pair_is_pinned() -> None:
    [table] = _source()["tables"]
    assert table["ref"] == TABLE_REF
    [validation] = table["validations"]
    assert validation["id"] == TABLE_REF
    assert validation["source_release"] == "2026"
    assert validation["compare"] == "exact"
    assert f"'{ZIP_MEMBER}'" in validation["direct_sql"]
    assert f"FROM {TABLE_REF}" in validation["odd_sql"]
    assert "read_json" not in validation["odd_sql"]
    for sql_field in ("direct_sql", "odd_sql"):
        assert "ORDER BY price_jpy_per_m2 DESC, serial_no" in validation[sql_field]


def test_mlit_land_prices_warnings_cover_the_main_traps() -> None:
    [table] = _source()["tables"]
    warnings = "\n".join(table["warnings"])
    assert "not transactions" in warnings
    assert "per tsubo" in warnings
    assert "stores 0.0" in warnings
    assert "Sites dropped before 2026 are missing" in warnings
    assert "from 2019 on" in warnings
