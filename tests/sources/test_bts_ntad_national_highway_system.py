from __future__ import annotations

from pathlib import Path

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "arcgis.bts.ntad.national-highway-system"
LAYER_URL = (
    "https://services.arcgis.com/xOi1kZaI0eWDREZv/arcgis/rest/services/"
    "NTAD_National_Highway_System/FeatureServer/0"
)
OUT_FIELDS = [
    "OBJECTID",
    "VERSION",
    "YEAR",
    "STFIPS",
    "CTFIPS",
    "ROUTEID",
    "BEGINPOINT",
    "ENDPOINT",
    "SIGN1",
    "SIGNT1",
    "SIGNN1",
    "LNAME",
    "NHS",
    "STATUS",
    "FCLASS",
    "FACILITYT",
    "THROUGH_LA",
    "SPEED_LIMI",
    "OWNERSHIP",
    "URBANCODE",
    "AADT",
    "AADT_COM",
    "AADT_SINGL",
    "FUT_AADT",
    "FUT_YEAR",
    "MILES",
]
SAMPLE_URL = (
    f"{LAYER_URL}/query?f=json&where=1%3D1&outFields={'%2C'.join(OUT_FIELDS)}"
    "&returnGeometry=false&orderByFields=OBJECTID&resultRecordCount=10"
)
FACADE_COLUMNS = [
    "objectid",
    "version",
    "year",
    "stfips",
    "ctfips",
    "routeid",
    "beginpoint",
    "endpoint",
    "sign1",
    "signt1",
    "signn1",
    "lname",
    "nhs",
    "status",
    "fclass",
    "facilityt",
    "through_lanes",
    "speed_limit",
    "ownership",
    "urbancode",
    "aadt",
    "aadt_combination_trucks",
    "aadt_single_unit_trucks",
    "future_aadt",
    "future_year",
    "miles",
]
VALIDATION_COLUMNS = "objectid, version, stfips, routeid, sign1, lname, nhs, aadt, miles"


def _load_source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def test_bts_ntad_national_highway_system_declares_arcgis_facade() -> None:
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
    assert source["license_url"] == "https://geodata.bts.gov/datasets/usdot::national-highway-system"
    assert "2025.08.08" in source["attribution"]
    assert source["release"]["latest"] == {"method": "static-arcgis-rest-query", "url": LAYER_URL}
    assert source["discovery"]["namespace"] == "odd.bts_ntad.latest"
    assert "'sql' AS reader" in source["discovery"]["discover_sql"]
    assert table["id"] == "national_highway_system"
    assert table["ref"] == "odd.bts_ntad.latest.national_highway_system"
    assert len(table["ask_for"]) == 4
    assert any("summed per route" in warning for warning in table["warnings"])
    assert any("metadata entry" in warning for warning in table["warnings"])
    assert validation["id"] == table["ref"]
    assert validation["compare"] == "exact"
    assert validation["order_by"] == ["objectid"]
    assert validation["limit"] == 5
    assert f"read_json('{SAMPLE_URL}')" in validation["direct_sql"]
    assert "FROM odd.bts_ntad.latest.national_highway_system" in validation["odd_sql"]
    assert "LOAD httpfs" not in validation["odd_sql"]
    for sql in (validation["direct_sql"], validation["odd_sql"]):
        assert f"SELECT {VALIDATION_COLUMNS}" in sql
        assert "ORDER BY objectid" in sql
        assert "LIMIT 5" in sql
    for fragment in [
        "national highway system",
        "federal highway administration",
        "routeid",
        "milepoint",
        "aadt",
        "unrestricted public use",
    ]:
        assert fragment in metadata


def test_bts_ntad_national_highway_system_columns_hint_cover_facade_columns() -> None:
    source = _load_source()
    columns_hint = source["tables"][0]["columns_hint"]
    assert list(columns_hint) == FACADE_COLUMNS
