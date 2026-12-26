from __future__ import annotations

import json
import re
from pathlib import Path

import duckdb
import pytest

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "emodnet.human-activities.aquaculture"
NAMESPACE = "odd.emodnet.latest"
WFS_URL = (
    "https://ows.emodnet-humanactivities.eu/wfs?service=WFS&version=2.0.0"
    "&request=GetFeature&typeNames=emodnet:{layer}&outputFormat=application/json"
)
LAYERS = {"aquaculture_finfish": "finfish", "aquaculture_shellfish": "shellfish"}
BLOCKED_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
    "getvariable", "current_setting", "duckdb_settings", "duckdb_secrets",
}
# DESCRIBE of ST_Read over each WFS GeoJSON layer on 2026-12-26 (DuckDB 2.0.0 + spatial).
COLUMNS = {
    "aquaculture_finfish": [
        "OGC_FID", "id", "gid", "site_id", "country", "owner_name", "status", "farm_type", "production",
        "producti_1", "purpose", "species_so", "point_info", "coast_dist", "position_c", "species_id",
        "eurostatcode", "eurospeciesgroup", "eurospeciesname", "geom",
    ],
    "aquaculture_shellfish": [
        "id", "site_id", "country", "owner", "area_name", "status", "farmtype", "prod_method", "prod_stage",
        "purpose", "species", "position_info", "point_def", "distance_to_shore_m", "costal_inland",
        "eurostatcode", "species_group", "species_name", "speciesid", "geom",
    ],
}


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _table(table_id: str) -> dict:
    return next(table for table in _source()["tables"] if table["id"] == table_id)


def test_emodnet_aquaculture_is_a_cc_by_keyless_wfs_geojson_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["requirements"] == {"duckdb_extensions": ["httpfs", "spatial"]}
    assert source["license_url"] == "https://creativecommons.org/licenses/by/4.0/"
    for fragment in ("CC BY 4.0", "EMODnet", "AND-International"):
        assert fragment in source["attribution"]
    assert source["discovery"]["namespace"] == NAMESPACE
    assert [table["id"] for table in source["tables"]] == list(LAYERS)


@pytest.mark.parametrize("table_id", LAYERS)
def test_emodnet_aquaculture_validation_pairs_compare_the_same_irish_sample(table_id: str) -> None:
    table = _table(table_id)
    [validation] = table["validations"]
    ref = f"{NAMESPACE}.{table_id}"
    reader = f"ST_Read('{WFS_URL.format(layer=LAYERS[table_id])}')"

    assert table["ref"] == validation["id"] == ref
    # EMODnet republishes the layers in place with no versioned history.
    assert validation["source_release_floats"] is True
    assert validation["compare"] == "exact"
    # site_id repeats per species, so it needs the species code as a tie-breaker.
    assert validation["order_by"] == ["site_id", "eurostatcode"]
    direct_select = validation["direct_sql"][validation["direct_sql"].index("SELECT"):]
    odd_select = validation["odd_sql"][validation["odd_sql"].index("SELECT"):]
    assert direct_select.replace(reader, ref) == odd_select
    assert "spatial" not in validation["odd_sql"]
    assert "geom" not in odd_select


def test_emodnet_aquaculture_discovery_is_safe_and_points_at_the_wfs_layers() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]

    assert not set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower())) & BLOCKED_TOKENS
    rows = duckdb.connect().execute(discover_sql).fetchall()
    assert rows == [(table_id, "st_read", WFS_URL.format(layer=layer)) for table_id, layer in LAYERS.items()]


@pytest.mark.parametrize("table_id", LAYERS)
def test_emodnet_aquaculture_geojson_fixture_keeps_one_row_per_site_and_species(
    table_id: str, tmp_path: Path
) -> None:
    con = duckdb.connect()
    try:
        con.execute("LOAD spatial;")
    except duckdb.Error:
        pytest.skip("spatial extension not available offline")

    layer = LAYERS[table_id]
    numeric = {"gid", "coast_dist", "distance_to_shore_m", "speciesid"}
    if table_id == "aquaculture_shellfish":
        numeric.add("id")
    # The finfish layer has no `id` property; GDAL takes it from the feature id.
    skipped = {"OGC_FID", "geom"} | ({"id"} if table_id == "aquaculture_finfish" else set())

    def feature(fid: int, site_id: str, code: str) -> dict:
        properties = {
            column: 1.5 if column in ("coast_dist", "distance_to_shore_m") else 1 if column in numeric else "n/a"
            for column in COLUMNS[table_id]
            if column not in skipped
        }
        properties.update(site_id=site_id, country="Ireland", eurostatcode=code)
        return {
            "type": "Feature",
            "id": f"{layer}.{fid}",
            "geometry": {"type": "Point", "coordinates": [-9.5, 53.2]},
            "properties": properties,
        }

    fixture = tmp_path / f"{layer}.json"
    features = [feature(1, "IE_1", "B"), feature(2, "IE_1", "A"), feature(3, "IE_2", "A")]
    fixture.write_text(json.dumps({"type": "FeatureCollection", "features": features}), encoding="utf-8")

    described = con.execute("DESCRIBE SELECT * FROM st_read(?)", [str(fixture)]).fetchall()
    assert [row[0] for row in described] == COLUMNS[table_id]
    assert con.execute(
        "SELECT count(*), count(DISTINCT site_id), count(DISTINCT (site_id, eurostatcode)) FROM st_read(?)",
        [str(fixture)],
    ).fetchone() == (3, 2, 3)


@pytest.mark.parametrize("table_id", LAYERS)
def test_emodnet_aquaculture_metadata_covers_shared_caveats(table_id: str) -> None:
    table = _table(table_id)
    warnings = "\n".join(table["warnings"])

    assert set(table["columns_hint"]) == set(COLUMNS[table_id])
    for fragment in ("count(DISTINCT site_id)", "not NULL", "latest floats", "CC BY 4.0", "AND-International"):
        assert fragment in warnings


def test_emodnet_aquaculture_warns_about_silent_gaps() -> None:
    finfish = "\n".join(_table("aquaculture_finfish")["warnings"])
    shellfish = "\n".join(_table("aquaculture_shellfish")["warnings"])

    assert "status = 'Active' silently removes Norway" in finfish
    # The WFS matches more features than it returns; Italy vanishes completely.
    assert "WFS is incomplete" in shellfish
    assert "Italy (133)" in shellfish
