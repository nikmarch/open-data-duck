from __future__ import annotations

import re
from pathlib import Path

import duckdb

from odd.registry import load_registry
from odd.source_coverage import classify_source, load_plan, source_categories


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "smithsonian_gvp.votw"
NAMESPACE = "odd.smithsonian_gvp.latest"
WFS_BASE = (
    "https://webservices.volcano.si.edu/geoserver/GVP-VOTW/ows"
    "?service=WFS&version=2.0.0&request=GetFeature&outputFormat=csv&typeName=GVP-VOTW:"
)
LAYERS = {
    "volcanoes": "Smithsonian_VOTW_Holocene_Volcanoes",
    "eruptions": "Smithsonian_VOTW_Holocene_Eruptions",
}
# Native ValidateSourceControlledSql tokenizes on non-alphanumerics and rejects these.
BLOCKED_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
    "getvariable", "current_setting", "duckdb_settings", "duckdb_secrets",
}
# The WFS CSV headers in layer order, as served on 2026-12-26. FID is GeoServer-internal.
VOLCANO_COLUMNS = [
    "FID", "Volcano_Number", "Volcano_Name", "Volcanic_Landform", "Primary_Volcano_Type", "Last_Eruption_Year",
    "Country", "Region", "Subregion", "Geological_Summary", "Latitude", "Longitude", "Elevation",
    "Tectonic_Setting", "Geologic_Epoch", "Evidence_Category", "Primary_Photo_Link", "Primary_Photo_Caption",
    "Primary_Photo_Credit", "Major_Rock_Type", "GeoLocation",
]
ERUPTION_COLUMNS = [
    "FID", "Volcano_Number", "Volcano_Name", "Eruption_Number", "Activity_Type", "ExplosivityIndexMax",
    "ExplosivityIndexModifier", "ActivityArea", "ActivityUnit", "StartEvidenceMethod", "StartDateYearModifier",
    "StartDateYear", "StartDateYearUncertainty", "StartDateDayModifier", "StartDateMonth", "StartDateDay",
    "StartDateDayUncertainty", "EndDateYearModifier", "EndDateYear", "EndDateYearUncertainty",
    "EndDateDayModifier", "EndDateMonth", "EndDateDay", "EndDateDayUncertainty", "GeoLocation",
]


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _tables() -> dict[str, dict]:
    return {table["id"]: table for table in _source()["tables"]}


def _discovery_rows() -> dict[str, str]:
    discover_sql = _source()["discovery"]["discover_sql"]
    rows = duckdb.connect().execute(discover_sql.rstrip().rstrip(";")).fetchall()
    assert [(name, reader) for name, reader, _ in rows] == [("volcanoes", "sql"), ("eruptions", "sql")]
    return {name: path for name, _, path in rows}


def _tokens(sql: str) -> set[str]:
    return set(re.findall(r"[A-Za-z0-9_]+", sql.lower()))


def test_gvp_is_a_keyless_cc0_wfs_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["categories"] == ["weather-climate-hazards", "science-culture"]
    assert source["geography"] == [{"level": "global"}]
    assert source["authority"].startswith("Global Volcanism Program, Department of Mineral Sciences")
    assert "Smithsonian Institution" in source["authority"]
    assert source["license_url"] == "https://volcano.si.edu/gvp_termsofuse.cfm"
    assert "CC0" in source["attribution"]
    assert "https://doi.org/10.5479/si.GVP.VOTW5-2025" in source["attribution"]
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert "auth" not in source
    assert source["release"]["latest"]["method"] == "static-url"
    assert source["discovery"]["namespace"] == NAMESPACE
    assert [table["id"] for table in source["tables"]] == ["volcanoes", "eruptions"]
    for legacy_field in ("duckdb", "description", "homepage", "ai", "tags", "topics"):
        assert legacy_field not in source


def test_gvp_is_classified_as_a_global_hazards_source() -> None:
    plan = load_plan(Path("docs/source-coverage.yml"))
    assert classify_source(SOURCE_ID, source_categories(SOURCE_ID), plan.classify) == ("weather-climate-hazards", "global")
    # The museum-objects prefix stays us-national; the volcano catalogue is global.
    assert classify_source("smithsonian.openaccess.objects", [], plan.classify)[1] == "us-national"


def test_gvp_discovery_is_safe_source_controlled_sql() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]
    assert not _tokens(discover_sql) & BLOCKED_TOKENS
    assert discover_sql.count(";") == 1

    paths = _discovery_rows()
    for table_id, layer in LAYERS.items():
        path = paths[table_id]
        assert ";" not in path
        assert not _tokens(path) & BLOCKED_TOKENS
        assert path == f"SELECT * EXCLUDE (FID) FROM read_csv('{WFS_BASE}{layer}', header = true)"
        assert len(duckdb.connect().extract_statements(path)) == 1


def test_gvp_facade_drops_fid_and_keeps_the_wfs_columns(tmp_path: Path) -> None:
    paths = _discovery_rows()
    fixtures = {
        "volcanoes": (
            VOLCANO_COLUMNS,
            [
                "Smithsonian_VOTW_Holocene_Volcanoes.fid--378727e0_1a2b167516a_-177b,371020,Reykjanes,Cluster,Crater rows,2025,"
                "Iceland,Iceland and Arctic Ocean,Iceland,\"The Reykjanes volcanic system, dotted with fissures.\","
                "63.817,-22.717,140,Rift zone / Oceanic crust (< 15 km),Holocene,Eruption Observed,"
                "https://volcano.si.edu/gallery/photos/GVP-01501.jpg,Caption,Credit,Basalt / Picro-Basalt,POINT (-22.717 63.817)",
                "Smithsonian_VOTW_Holocene_Volcanoes.fid--378727e0_1a2b167516a_-177a,370020,Helgrindur,Cluster,Volcanic field,,"
                "Iceland,Iceland and Arctic Ocean,Iceland,Summary,64.87,-23.25,986,Rift zone / Oceanic crust (< 15 km),Holocene,"
                "Evidence Credible,,,,Basalt / Picro-Basalt,POINT (-23.25 64.87)",
            ],
        ),
        "eruptions": (
            ERUPTION_COLUMNS,
            [
                "Smithsonian_VOTW_Holocene_Eruptions.fid--378727e0_1a2b167516a_18c1,273083,Pinatubo,16867,Confirmed Eruption,6,,"
                "Summit,,Observations: Reported,,1991,,,4,2,,,1991,,,9,2,,POINT (120.35 15.13)",
                "Smithsonian_VOTW_Holocene_Eruptions.fid--378727e0_1a2b167516a_18c2,273083,Pinatubo,16868,Uncertain Eruption,,?,"
                ",Tephra layer B,Isotopic: 14C (uncalibrated),?,-3550,100,,0,0,,,,,,0,0,,POINT (120.35 15.13)",
            ],
        ),
    }
    con = duckdb.connect()
    local_sql: dict[str, str] = {}
    for table_id, (columns, rows) in fixtures.items():
        fixture = tmp_path / f"{table_id}.csv"
        fixture.write_text("\n".join([",".join(columns), *rows]) + "\n", encoding="utf-8")
        # The same facade SQL, pointed at the fixture instead of the WFS URL.
        local_sql[table_id] = paths[table_id].replace(f"'{WFS_BASE}{LAYERS[table_id]}'", f"'{fixture.as_posix()}'")
        described = con.execute(f"DESCRIBE SELECT * FROM ({local_sql[table_id]})").fetchall()
        assert [row[0] for row in described] == columns[1:], table_id
        assert "FID" not in [row[0] for row in described]

    volcanoes = con.execute(
        "SELECT Volcano_Number, Volcano_Name, Last_Eruption_Year, Elevation, Latitude"
        f" FROM ({local_sql['volcanoes']}) ORDER BY Volcano_Number"
    ).fetchall()
    assert volcanoes == [(370020, "Helgrindur", None, 986, 64.87), (371020, "Reykjanes", 2025, 140, 63.817)]

    eruptions = con.execute(
        "SELECT Eruption_Number, Activity_Type, ExplosivityIndexMax, StartDateYear, StartDateMonth, EndDateYear"
        f" FROM ({local_sql['eruptions']}) ORDER BY Eruption_Number"
    ).fetchall()
    assert eruptions == [(16867, "Confirmed Eruption", 6, 1991, 4, 1991), (16868, "Uncertain Eruption", None, -3550, 0, None)]


def test_gvp_tables_have_matching_validation_pairs() -> None:
    tables = _tables()
    for table_id, layer in LAYERS.items():
        table = tables[table_id]
        ref = f"{NAMESPACE}.{table_id}"
        assert table["ref"] == ref
        assert table["rows_basis"] == "full"
        assert table["rows_estimate"] > 0
        assert "FID" not in table["columns_hint"]

        (validation,) = table["validations"]
        assert validation["id"] == ref
        assert validation["release"] == "latest"
        assert validation["source_release_floats"] is True
        assert validation["compare"] == "exact"
        assert validation["limit"] == 10

        direct_sql, odd_sql = validation["direct_sql"], validation["odd_sql"]
        assert f"read_csv('{WFS_BASE}{layer}', header = true)" in direct_sql
        assert f"FROM {ref}\n" in odd_sql
        assert "read_csv" not in odd_sql
        assert "spatial" not in odd_sql
        # Same projection and same filter/order/limit tail on both sides.
        select = lambda sql: sql[sql.index("SELECT ") : sql.index("\nFROM ")]
        tail = lambda sql: sql[sql.index("WHERE ") :]
        assert select(direct_sql) == select(odd_sql)
        assert tail(direct_sql) == tail(odd_sql)


def test_gvp_columns_hint_names_real_wfs_columns() -> None:
    tables = _tables()
    assert set(tables["volcanoes"]["columns_hint"]) <= set(VOLCANO_COLUMNS) - {"FID"}
    assert set(tables["eruptions"]["columns_hint"]) <= set(ERUPTION_COLUMNS) - {"FID"}
    assert set(tables["volcanoes"]["key_columns"]) <= set(VOLCANO_COLUMNS) - {"FID"}
    assert set(tables["eruptions"]["key_columns"]) <= set(ERUPTION_COLUMNS) - {"FID"}
    assert tables["volcanoes"]["validations"][0]["order_by"] == ["Volcano_Number"]
    assert tables["eruptions"]["validations"][0]["order_by"] == ["Eruption_Number"]


def test_gvp_warnings_cover_dates_vei_and_live_counts() -> None:
    tables = _tables()
    volcano_warnings = "\n".join(tables["volcanoes"]["warnings"])
    eruption_warnings = "\n".join(tables["eruptions"]["warnings"])

    assert "Holocene volcanoes only" in volcano_warnings
    assert "Last_Eruption_Year is NULL" in volcano_warnings
    assert "not an ISO code" in volcano_warnings
    assert "gdacs.events" in volcano_warnings
    assert "FID column is dropped" in volcano_warnings

    assert "0 meaning an unknown month or day" in eruption_warnings
    assert "negative years meaning BCE" in eruption_warnings
    assert "ExplosivityIndexMax is NULL" in eruption_warnings
    assert "Confirmed Eruption" in eruption_warnings
    assert "join to volcanoes on Volcano_Number" in eruption_warnings
    assert "LEFT JOIN" in eruption_warnings
    assert "gdacs.events" in eruption_warnings
    for table in tables.values():
        assert any("continuously" in warning for warning in table["warnings"])
        assert any("Content-Length" in warning for warning in table["warnings"])
