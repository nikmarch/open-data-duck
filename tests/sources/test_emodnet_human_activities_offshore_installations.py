from __future__ import annotations

import json
import re
from pathlib import Path

import duckdb
import pytest

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "emodnet.human-activities.offshore-installations"
REF = "odd.emodnet.latest.offshore_installations"
WFS_URL = (
    "https://ows.emodnet-humanactivities.eu/wfs?service=WFS&version=2.0.0"
    "&request=GetFeature&typeNames=emodnet:platforms&outputFormat=application/json"
)
BLOCKED_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
    "getvariable", "current_setting", "duckdb_settings", "duckdb_secrets",
}
# DESCRIBE of ST_Read over the WFS GeoJSON on 2026-12-30 (DuckDB 2.0.0 + spatial).
COLUMNS = [
    "OGC_FID", "id", "country", "platformid", "current_status", "name", "category", "function", "operator",
    "location_blocks", "primary_production", "weight_sub", "weight_top", "production_start", "valid_from",
    "valid_to", "water_depth", "coast_dist", "remarks", "geom",
]


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def test_emodnet_offshore_installations_is_a_cc_by_keyless_wfs_geojson_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["requirements"] == {"duckdb_extensions": ["httpfs", "spatial"]}
    assert source["license_url"] == "https://creativecommons.org/licenses/by/4.0/"
    for fragment in ("CC BY 4.0", "EMODnet", "Cogea Srl"):
        assert fragment in source["attribution"]
    assert source["discovery"]["namespace"] == "odd.emodnet.latest"
    assert source["release"]["latest"]["url"] == WFS_URL
    assert [table["ref"] for table in source["tables"]] == [REF]


def test_emodnet_offshore_installations_validation_pair_compares_the_same_danish_sample() -> None:
    [validation] = _source()["tables"][0]["validations"]

    assert validation["id"] == REF
    # EMODnet republishes the layer in place with no versioned history.
    assert validation["source_release_floats"] is True
    assert validation["compare"] == "exact"
    # platformid is unique within Denmark, though not across the whole layer.
    assert validation["order_by"] == ["platformid"]
    direct_select = validation["direct_sql"][validation["direct_sql"].index("SELECT"):]
    odd_select = validation["odd_sql"][validation["odd_sql"].index("SELECT"):]
    assert direct_select.replace(f"ST_Read('{WFS_URL}')", REF) == odd_select
    assert "spatial" not in validation["odd_sql"]
    assert "geom" not in odd_select


def test_emodnet_offshore_installations_discovery_is_safe_and_points_at_the_wfs_url() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]

    assert not set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower())) & BLOCKED_TOKENS
    assert duckdb.connect().execute(discover_sql).fetchall() == [("offshore_installations", "st_read", WFS_URL)]


def test_emodnet_offshore_installations_geojson_fixture_matches_the_documented_columns(tmp_path: Path) -> None:
    con = duckdb.connect()
    try:
        con.execute("LOAD spatial;")
    except duckdb.Error:
        pytest.skip("spatial extension not available offline")

    def feature(fid: int, **values: object) -> dict:
        # OGC_FID, id and geom come from GDAL, not from the feature properties.
        properties = {column: None for column in COLUMNS if column not in ("OGC_FID", "id", "geom")}
        return {
            "type": "Feature",
            "id": f"platforms.{fid}",
            "geometry": {"type": "Point", "coordinates": [4.7, 55.7]},
            "properties": properties | values,
        }

    features = [
        feature(1, country="Denmark", platformid="DK02", water_depth=42.0, valid_from="19720101"),
        feature(2, country="United Kingdom", platformid="a87d", water_depth=0.0),
        feature(3, country="Croatia", platformid=None, water_depth=38.0),
    ]
    fixture = tmp_path / "platforms.json"
    fixture.write_text(json.dumps({"type": "FeatureCollection", "features": features}), encoding="utf-8")

    described = con.execute("DESCRIBE SELECT * FROM st_read(?)", [str(fixture)]).fetchall()
    assert [row[0] for row in described] == COLUMNS
    # The documented recipes: 0 depth is missing, and valid_from parses as yyyymmdd text.
    assert con.execute(
        "SELECT avg(nullif(water_depth, 0)), min(year(try_strptime(valid_from, '%Y%m%d'))) FROM st_read(?)",
        [str(fixture)],
    ).fetchone() == (40.0, 1972)


def test_emodnet_offshore_installations_metadata_covers_silent_traps() -> None:
    table = _source()["tables"][0]
    warnings = "\n".join(table["warnings"])

    assert set(table["columns_hint"]) == set(COLUMNS)
    for fragment in (
        "silently removes the United Kingdom",
        "nullif(water_depth, 0)",
        "platformid is not a key",
        "Romania has no rows",
        "20520101",
        "latest floats",
        "CC BY 4.0",
        "Cogea Srl",
    ):
        assert fragment in warnings
