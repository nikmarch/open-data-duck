from __future__ import annotations

from pathlib import Path

import duckdb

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


def test_bts_ntad_national_highway_system_declares_bounded_arcgis_rest_facade() -> None:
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
    assert f"read_json(''{SAMPLE_URL}'')" in source["discovery"]["discover_sql"]
    assert "outFields=*" not in source["discovery"]["discover_sql"]
    assert "returnGeometry=false" in source["discovery"]["discover_sql"]
    assert table["id"] == "national_highway_system"
    assert table["ref"] == "odd.bts_ntad.latest.national_highway_system"
    assert len(table["ask_for"]) == 4
    assert any("492,005" in warning for warning in table["warnings"])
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


def test_bts_ntad_national_highway_system_discover_sql_path_binds_offline() -> None:
    source = _load_source()
    connection = duckdb.connect()
    discovered = connection.execute(source["discovery"]["discover_sql"]).fetchone()
    assert discovered is not None
    name, reader, path = discovered
    assert name == "national_highway_system"
    assert reader == "sql"
    assert ";" not in path
    assert path.count(f"read_json('{SAMPLE_URL}')") == 1
    assert "year(epoch_ms(feature.attributes.FUT_YEAR)) AS future_year" in path
    assert path.rstrip().endswith("ORDER BY objectid")
    for column in FACADE_COLUMNS:
        assert f" AS {column}" in path

    # Bind the nested facade SQL against a local fixture shaped like the ArcGIS
    # query response so the projection parses without touching the network.
    local_sql = path.replace(f"read_json('{SAMPLE_URL}')", "arcgis_fixture")
    connection.execute(
        """
        CREATE TEMP TABLE arcgis_fixture AS
        SELECT [
          {'attributes': {
            'OBJECTID': 1, 'VERSION': '2025.08.08', 'YEAR': 2020, 'STFIPS': 2, 'CTFIPS': 290,
            'ROUTEID': '1260000X000', 'BEGINPOINT': 157.02, 'ENDPOINT': 176.061,
            'SIGN1': 'S11', 'SIGNT1': 'S', 'SIGNN1': '11', 'LNAME': 'James Dalton Hwy',
            'NHS': 7, 'STATUS': 1, 'FCLASS': 3, 'FACILITYT': 2, 'THROUGH_LA': 2,
            'SPEED_LIMI': 50, 'OWNERSHIP': 1, 'URBANCODE': 99999, 'AADT': 140,
            'AADT_COM': 55, 'AADT_SINGL': 49, 'FUT_AADT': 290,
            'FUT_YEAR': 2208902400000::BIGINT, 'MILES': 17.912424::DOUBLE
          }}
        ] AS features
        """
    )
    rows = connection.execute(local_sql).fetchall()
    assert len(rows) == 1
    row = dict(zip(FACADE_COLUMNS, rows[0]))
    assert row["objectid"] == 1
    assert row["routeid"] == "1260000X000"
    assert row["lname"] == "James Dalton Hwy"
    assert row["nhs"] == 7
    assert row["future_year"] == 2039
    assert row["miles"] == 17.912424
