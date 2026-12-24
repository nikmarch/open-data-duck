from __future__ import annotations

import json
import re
from pathlib import Path

import duckdb
import pytest

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "marineregions.maritime-boundaries.eez"
NAMESPACE = "odd.marineregions.latest"
REF = f"{NAMESPACE}.eez"
# Every attribute of the layer, in WFS schema order, and nothing else: the facade is attributes-only
# because a full-geometry GetFeature for the layer takes minutes while attributes take ~2 s.
ATTRIBUTES = [
    "mrgid", "geoname", "mrgid_ter1", "pol_type", "mrgid_sov1", "territory1", "iso_ter1", "sovereign1",
    "mrgid_ter2", "mrgid_sov2", "territory2", "iso_ter2", "sovereign2",
    "mrgid_ter3", "mrgid_sov3", "territory3", "iso_ter3", "sovereign3",
    "x_1", "y_1", "mrgid_eez", "area_km2", "iso_sov1", "iso_sov2", "iso_sov3",
    "un_sov1", "un_sov2", "un_sov3", "un_ter1", "un_ter2", "un_ter3",
]
WFS_URL = (
    "https://geo.vliz.be/geoserver/MarineRegions/wfs?service=WFS&version=1.1.0"
    "&request=GetFeature&typeName=MarineRegions:eez&outputFormat=json&sortBy=mrgid"
    "&propertyName=" + ",".join(ATTRIBUTES)
)
SELECTED = "SELECT mrgid, geoname, sovereign1, iso_ter1, pol_type, area_km2"
BLOCKED_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
    "getvariable", "current_setting", "duckdb_settings", "duckdb_secrets",
}
# DESCRIBE of ST_Read over the attributes-only WFS GeoJSON on 2026-12-24 (DuckDB 2.0.0 + spatial).
COLUMNS = ["OGC_FID", "id", *ATTRIBUTES, "geom"]


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def test_marineregions_eez_is_a_cc_by_keyless_wfs_geojson_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["categories"] == ["boundaries-places", "oceans-marine"]
    assert source["requirements"] == {"duckdb_extensions": ["httpfs", "spatial"]}
    assert source["license_url"] == "https://www.marineregions.org/disclaimer.php"
    assert "CC BY 4.0" in source["attribution"]
    # Preferred product citation from marineregions.org/sources.php.
    assert "Flanders Marine Institute (2023)" in source["attribution"]
    assert "version 12" in source["attribution"]
    assert "https://doi.org/10.14284/632" in source["attribution"]
    assert source["discovery"]["namespace"] == NAMESPACE
    assert [table["id"] for table in source["tables"]] == ["eez"]
    assert source["release"]["latest"]["url"] == WFS_URL
    for legacy_field in ("duckdb", "description", "homepage", "ai", "tags", "topics"):
        assert legacy_field not in source


def test_marineregions_eez_validation_pair_compares_the_same_lowest_mrgid_sample() -> None:
    table = _source()["tables"][0]
    [validation] = table["validations"]

    assert table["ref"] == REF
    assert validation["id"] == REF
    assert validation["release"] == "latest"
    # The WFS always serves the current Maritime Boundaries release and keeps no history.
    assert validation["source_release_floats"] is True
    assert "source_release" not in validation
    assert validation["compare"] == "exact"
    assert validation["order_by"] == ["mrgid"]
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
        assert "ORDER BY mrgid" in sql
        assert "LIMIT 5" in sql
        assert "geom" not in sql


def test_marineregions_eez_discovery_is_safe_and_points_at_the_attributes_only_wfs_url() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]

    tokens = set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower()))
    assert not tokens & BLOCKED_TOKENS
    assert discover_sql.count(";") == 1

    rows = duckdb.connect().execute(discover_sql.rstrip().rstrip(";")).fetchall()
    assert rows == [("eez", "st_read", WFS_URL)]
    # The facade must stay attributes-only: no geometry property, and a deterministic server-side order.
    [(_, _, path)] = rows
    assert "propertyName=" + ",".join(ATTRIBUTES) in path
    assert "geom" not in path.split("propertyName=")[1]
    assert "sortBy=mrgid" in path
    assert "maxFeatures" not in path


def test_marineregions_eez_discovery_reads_geojson_fixture(tmp_path: Path) -> None:
    con = duckdb.connect()
    try:
        con.execute("LOAD spatial;")
    except duckdb.Error:
        pytest.skip("spatial extension not available offline")

    def feature(fid: int, **properties: object) -> dict:
        props: dict[str, object] = {column: None for column in ATTRIBUTES}
        props.update(properties)
        # GeoServer returns features with a null geometry when propertyName omits it.
        return {"type": "Feature", "id": f"eez.{fid}", "geometry": None, "properties": props}

    fixture = tmp_path / "eez.json"
    fixture.write_text(
        json.dumps(
            {
                "type": "FeatureCollection",
                "features": [
                    feature(
                        214, mrgid=3293, geoname="Belgian Exclusive Economic Zone", mrgid_ter1=14, pol_type="200NM",
                        mrgid_sov1=14, territory1="Belgium", iso_ter1="BEL", sovereign1="Belgium", x_1=2.72132,
                        y_1=51.46321, mrgid_eez=3293, area_km2=3531, iso_sov1="BEL", un_sov1=56, un_ter1=56,
                    ),
                    feature(
                        215, mrgid=5668, geoname="Dutch Exclusive Economic Zone", mrgid_ter1=15, pol_type="200NM",
                        mrgid_sov1=15, territory1="Netherlands", iso_ter1="NLD", sovereign1="Netherlands",
                        x_1=4.18649, y_1=53.61335, mrgid_eez=5668, area_km2=64292, iso_sov1="NLD", un_sov1=528,
                        un_ter1=528,
                    ),
                    # Two-party joint regime: second attribution filled, third empty.
                    feature(
                        300, mrgid=48961, geoname="Joint regime area: Jamaica / Colombia", pol_type="Joint regime",
                        territory1="Jamaica", iso_ter1="JAM", sovereign1="Jamaica", territory2="Colombia",
                        iso_ter2="COL", sovereign2="Colombia", mrgid_eez=48961, area_km2=16219, iso_sov1="JAM",
                        iso_sov2="COL",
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
        f"{SELECTED} FROM {reader}(?) ORDER BY mrgid LIMIT 5",
        [str(fixture)],
    ).fetchall()
    assert result == [
        (3293, "Belgian Exclusive Economic Zone", "Belgium", "BEL", "200NM", 3531),
        (5668, "Dutch Exclusive Economic Zone", "Netherlands", "NLD", "200NM", 64292),
        (48961, "Joint regime area: Jamaica / Colombia", "Jamaica", "JAM", "Joint regime", 16219),
    ]
    assert con.execute(f"SELECT count(geom) FROM {reader}(?)", [str(fixture)]).fetchone() == (0,)


def test_marineregions_eez_metadata_covers_caveats() -> None:
    table = _source()["tables"][0]
    hints = table["columns_hint"]
    warnings = "\n".join(table["warnings"])

    assert set(hints) == set(COLUMNS)
    assert "always NULL" in hints["geom"]
    assert "primary key" in hints["mrgid"]
    for fragment in (
        # Purpose caveat required by the licence review on the issue.
        "Scientific, educational and research use only",
        "not meant for legal, economical",
        "no legal value whatsoever",
        "https://www.marineregions.org/disclaimer.php",
        "pol_type",
        "Overlapping claim",
        "Joint regime",
        "attributes only",
        "geom is always NULL",
        "CQL_FILTER",
        "territory1 <> sovereign1",
        "latest floats",
        "version 12",
        "do not redistribute",
        "CC BY 4.0",
        "285 polygons",
    ):
        assert fragment in warnings
    for item in table["warnings"] + table["ask_for"]:
        assert isinstance(item, str)
