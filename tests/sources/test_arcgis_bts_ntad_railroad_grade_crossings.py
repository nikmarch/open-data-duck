from __future__ import annotations

from pathlib import Path


from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "arcgis.bts.ntad.railroad-grade-crossings"
TABLE_REF = "odd.bts_ntad.latest.railroad_grade_crossings"
LAYER_URL = (
    "https://services.arcgis.com/xOi1kZaI0eWDREZv/arcgis/rest/services/"
    "NTAD_Railroad_Grade_Crossings/FeatureServer/0"
)
OUT_FIELDS = [
    "OBJECTID",
    "CrossingID",
    "StateAbbreviation",
    "COUNTYNAME",
    "CITYNAME",
    "RailroadCode",
    "STREET",
    "HighwayName",
    "CrossingType",
    "CrossingPosition",
    "WDCODE",
    "WhistleBan",
    "AnnualAverageDailyTrafficCount",
    "NumberOfMainTracks",
    "LATDD",
    "LONGDD",
]
SAMPLE_URL = (
    f"{LAYER_URL}/query?f=json&where=1%3D1&outFields={'%2C'.join(OUT_FIELDS)}"
    "&returnGeometry=false&orderByFields=OBJECTID&resultRecordCount=10"
)
FACADE_COLUMNS = [
    "objectid",
    "crossing_id",
    "state",
    "county_name",
    "city_name",
    "railroad_code",
    "street",
    "highway_name",
    "crossing_type",
    "crossing_position",
    "warning_device_code",
    "whistle_ban",
    "aadt",
    "main_tracks",
    "latdd",
    "longdd",
]
COMPARED_COLUMNS = (
    "objectid, crossing_id, state, county_name, railroad_code, street, "
    "crossing_type, crossing_position, latdd, longdd"
)


def _load_source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def test_bts_ntad_railroad_grade_crossings_declares_arcgis_facade() -> None:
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
        ]
    ).casefold()

    assert source["status"] == "candidate"
    assert source["source_type"] == "arcgis"
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["license_url"] == "https://geodata.bts.gov/datasets/usdot::railroad-grade-crossings"
    assert source["release"]["latest"]["method"] == "static-arcgis-rest-query"
    assert source["release"]["latest"]["url"] == LAYER_URL
    assert source["discovery"]["namespace"] == "odd.bts_ntad.latest"
    assert len(source["tables"]) == 1
    assert table["id"] == "railroad_grade_crossings"
    assert table["ref"] == TABLE_REF
    assert validation["id"] == table["ref"]
    assert validation["compare"] == "exact"
    assert validation["order_by"] == ["objectid"]
    assert validation["limit"] == 5
    assert validation["direct_sql"].startswith("INSTALL httpfs;\nLOAD httpfs;\n")
    assert f"read_json('{SAMPLE_URL}')" in validation["direct_sql"]
    assert "returnGeometry=false" in validation["direct_sql"]
    assert "outFields=*" not in validation["direct_sql"]
    assert f"FROM {TABLE_REF}" in validation["odd_sql"]
    assert "LOAD httpfs" not in validation["odd_sql"]
    for sql in (validation["direct_sql"], validation["odd_sql"]):
        assert COMPARED_COLUMNS in sql
        assert "ORDER BY objectid" in sql
        assert "LIMIT 5" in sql
    for fragment in [
        "national highway-rail crossing inventory",
        "crossingid",
        "unrestricted public use",
        "self-reported",
    ]:
        assert fragment in metadata


def test_bts_ntad_railroad_grade_crossings_columns_hint_cover_facade_columns() -> None:
    source = _load_source()
    columns_hint = source["tables"][0]["columns_hint"]
    assert list(columns_hint) == FACADE_COLUMNS
