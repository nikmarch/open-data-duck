from __future__ import annotations

import json
import re
from pathlib import Path

import duckdb

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "emodnet.human-activities.wind-farms"
NAMESPACE = "odd.emodnet.latest"
REF = f"{NAMESPACE}.offshore_wind_farms"
WFS_URL = (
    "https://ows.emodnet-humanactivities.eu/wfs?service=WFS&version=2.0.0"
    "&request=GetFeature&typeNames=emodnet:windfarmspoly&outputFormat=application/json"
)
SELECTED = "SELECT name, country, n_turbines, power_mw, year, type_inst"
FILTER = "WHERE country = 'Denmark' AND status = 'Production'"
BLOCKED_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
    "getvariable", "current_setting", "duckdb_settings", "duckdb_secrets",
}
# DESCRIBE of ST_Read over the WFS GeoJSON on 2026-12-22 (DuckDB 2.0.0 + spatial).
COLUMNS = [
    "OGC_FID", "id", "country", "name", "n_turbines", "power_mw", "status", "type_inst",
    "updateyear", "year", "dist_coast", "area_sqkm", "notes", "shape_leng", "shape_area", "geom",
]


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def test_emodnet_wind_farms_is_a_cc_by_keyless_wfs_geojson_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["requirements"] == {"duckdb_extensions": ["httpfs", "spatial"]}
    assert source["license_url"] == "https://creativecommons.org/licenses/by/4.0/"
    assert "CC BY 4.0" in source["attribution"]
    assert "EMODnet" in source["attribution"]
    assert "CETMAR" in source["attribution"]
    assert source["discovery"]["namespace"] == NAMESPACE
    assert [table["id"] for table in source["tables"]] == ["offshore_wind_farms"]
    assert source["release"]["latest"]["url"] == WFS_URL
    for legacy_field in ("duckdb", "description", "homepage", "ai", "tags", "topics"):
        assert legacy_field not in source


def test_emodnet_wind_farms_validation_pair_compares_the_same_danish_sample() -> None:
    table = _source()["tables"][0]
    [validation] = table["validations"]

    assert table["ref"] == REF
    assert validation["id"] == REF
    assert validation["release"] == "latest"
    # EMODnet republishes the layer in place with no versioned history.
    assert validation["source_release_floats"] is True
    assert "source_release" not in validation
    assert validation["compare"] == "exact"
    assert validation["order_by"] == ["power_mw", "name"]
    assert validation["limit"] == 5
    assert f"ST_Read('{WFS_URL}')" in validation["direct_sql"]
    assert "LOAD spatial;" in validation["direct_sql"]
    assert "LOAD httpfs;" in validation["direct_sql"]
    assert "odd." not in validation["direct_sql"]
    assert f"FROM {REF}" in validation["odd_sql"]
    assert "ST_Read" not in validation["odd_sql"]
    # The facade example should not leak reader setup; the facade loads spatial itself.
    assert "spatial" not in validation["odd_sql"]
    for sql in (validation["direct_sql"], validation["odd_sql"]):
        assert SELECTED in sql
        assert FILTER in sql
        assert "ORDER BY power_mw DESC, name" in sql
        assert "LIMIT 5" in sql
        # geom is GEOMETRY and cannot be compared exactly across readers.
        assert "geom" not in sql


def test_emodnet_wind_farms_discovery_is_safe_and_points_at_the_wfs_url() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]

    tokens = set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower()))
    assert not tokens & BLOCKED_TOKENS
    assert discover_sql.count(";") == 1

    rows = duckdb.connect().execute(discover_sql.rstrip().rstrip(";")).fetchall()
    assert rows == [("offshore_wind_farms", "st_read", WFS_URL)]


def test_emodnet_wind_farms_discovery_reads_geojson_fixture(tmp_path: Path) -> None:
    con = duckdb.connect()
    try:
        con.execute("LOAD spatial;")
    except duckdb.Error:
        import pytest

        pytest.skip("spatial extension not available offline")

    def feature(fid: int, **properties: object) -> dict:
        props: dict[str, object] = {column: None for column in COLUMNS if column not in ("OGC_FID", "geom")}
        props.update(properties)
        return {
            "type": "Feature",
            "id": f"windfarmspoly.{fid}",
            "geometry": {
                "type": "MultiPolygon",
                "coordinates": [[[[12.0, 55.0], [12.1, 55.0], [12.1, 55.1], [12.0, 55.1], [12.0, 55.0]]]],
            },
            "properties": props,
        }

    fixture = tmp_path / "windfarmspoly.json"
    fixture.write_text(
        json.dumps(
            {
                "type": "FeatureCollection",
                "features": [
                    feature(
                        1, id="windfarmspoly.1", country="Denmark", name="Kriegers Flak K2-K3", n_turbines=72,
                        power_mw=605.0, status="Production", type_inst="Grounded", updateyear="2026", year="2021",
                        dist_coast=15000.0, area_sqkm=132.0, notes=None, shape_leng=0.0, shape_area=0.0,
                    ),
                    feature(
                        2, id="windfarmspoly.2", country="Denmark", name="Rodsand II", n_turbines=90,
                        power_mw=207.0, status="Production", type_inst=None, updateyear="2026", year="2010",
                        dist_coast=4000.0, area_sqkm=35.0, notes=None, shape_leng=0.0, shape_area=0.0,
                    ),
                    # Planned lease area: NULL year, NULL capacity, must be excluded by the status filter.
                    feature(
                        3, id="windfarmspoly.3", country="Denmark", name="Nordsoen I", n_turbines=None,
                        power_mw=None, status="Planned", type_inst=None, updateyear="2026", year=None,
                        dist_coast=50000.0, area_sqkm=800.0, notes=None, shape_leng=0.0, shape_area=0.0,
                    ),
                    feature(
                        4, id="windfarmspoly.4", country="Germany", name="Alpha Ventus", n_turbines=12,
                        power_mw=60.0, status="Production", type_inst="Grounded", updateyear="2026", year="2010",
                        dist_coast=45000.0, area_sqkm=4.0, notes=None, shape_leng=0.0, shape_area=0.0,
                    ),
                ],
            }
        ),
        encoding="utf-8",
    )

    [(_, reader, _)] = con.execute(_source()["discovery"]["discover_sql"].rstrip().rstrip(";")).fetchall()
    assert reader == "st_read"
    described = con.execute(f"DESCRIBE SELECT * FROM {reader}(?)", [str(fixture)]).fetchall()
    assert [row[0] for row in described] == COLUMNS
    result = con.execute(
        f"{SELECTED} FROM {reader}(?) {FILTER} ORDER BY power_mw DESC, name LIMIT 5",
        [str(fixture)],
    ).fetchall()
    assert result == [
        ("Kriegers Flak K2-K3", "Denmark", 72, 605.0, "2021", "Grounded"),
        ("Rodsand II", "Denmark", 90, 207.0, "2010", None),
    ]


def test_emodnet_wind_farms_metadata_covers_caveats() -> None:
    table = _source()["tables"][0]
    hints = table["columns_hint"]
    warnings = "\n".join(table["warnings"])

    assert set(hints) == set(COLUMNS)
    assert "MultiPolygon" in hints["geom"]
    assert "TRY_CAST" in hints["year"]
    for fragment in (
        "status = 'Production'",
        "year is VARCHAR",
        "power_mw is NULL",
        "1.2 MB",
        "spatial extension",
        "latest floats",
        "emodnet:windfarms",
        "CC BY 4.0",
        "CETMAR",
        "511 polygons",
    ):
        assert fragment in warnings
    for item in table["warnings"] + table["ask_for"]:
        assert isinstance(item, str)
