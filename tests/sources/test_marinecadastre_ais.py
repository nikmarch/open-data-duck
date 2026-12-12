from __future__ import annotations

import json
from pathlib import Path

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "marinecadastre.ais"
TABLE_REF = "odd.marinecadastre.latest.vessel_positions_daily"
EXPECTED_COLUMNS = [
    "MMSI",
    "BaseDateTime",
    "LAT",
    "LON",
    "SOG",
    "COG",
    "Heading",
    "VesselName",
    "IMO",
    "CallSign",
    "VesselType",
    "Status",
    "Length",
    "Width",
    "Draft",
    "Cargo",
    "TransceiverClass",
]


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def test_marinecadastre_ais_declares_zipfs_daily_facade() -> None:
    source = _source()
    table = source["tables"][0]
    validation = table["validations"][0]

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["requirements"] == {"duckdb_extensions": [{"name": "zipfs", "repository": "community"}]}
    assert source["license_url"] == "https://marinecadastre.gov/ais/"
    assert "MarineCadastre.gov" in source["attribution"]

    assert table["id"] == "vessel_positions_daily"
    assert table["ref"] == TABLE_REF
    assert list(table["columns_hint"]) == EXPECTED_COLUMNS
    assert any("marinecadastre_ais_day" in item for item in table["ask_for"])
    assert any("2018-04-05" in warning and "671127" in warning for warning in table["warnings"])
    assert any("not seekable" in warning for warning in table["warnings"])
    assert any("511" in warning for warning in table["warnings"])

    assert validation["id"] == TABLE_REF
    assert validation["release"] == "latest"
    assert validation["source_release"] == "2018-04-05"
    assert "INSTALL zipfs FROM community" in validation["direct_sql"]
    assert (
        "read_csv('zip://https://coast.noaa.gov/htdata/CMSP/AISDataHandler/2018/AIS_2018_04_05.zip/AIS_2018_04_05.csv'"
        in validation["direct_sql"]
    )
    assert f"FROM {TABLE_REF}" in validation["odd_sql"]
    assert validation["compare"] == "exact"


def test_marinecadastre_ais_release_pins_a_small_published_day() -> None:
    source = _source()
    release = source["release"]

    assert release["latest"]["method"] == "static-daily-zip-member"
    assert release["latest"]["url"] == "https://coast.noaa.gov/htdata/CMSP/AISDataHandler/2018/AIS_2018_04_05.zip"
    assert release["latest"]["resolve_sql"].strip() == "SELECT '2018-04-05' AS release;"
    assert release["pinned"] == {"duckdb_setting": "marinecadastre_ais_day", "example": "2018-04-05"}


def test_marinecadastre_ais_discovery_builds_zip_member_path_from_release_day() -> None:
    import duckdb

    source = _source()
    discovery = source["discovery"]
    assert discovery["namespace"] == "odd.marinecadastre.latest"
    assert "'read_csv' AS reader" in discovery["discover_sql"]

    for day, expected_path in [
        (
            "2018-04-05",
            "zip://https://coast.noaa.gov/htdata/CMSP/AISDataHandler/2018/AIS_2018_04_05.zip/AIS_2018_04_05.csv",
        ),
        (
            "2023-01-01",
            "zip://https://coast.noaa.gov/htdata/CMSP/AISDataHandler/2023/AIS_2023_01_01.zip/AIS_2023_01_01.csv",
        ),
    ]:
        rows = duckdb.connect().execute(discovery["discover_sql"].replace("{release}", day)).fetchall()
        assert len(rows) == 1
        name, reader, path, layer, reader_options = rows[0]
        assert name == "vessel_positions_daily"
        assert reader == "read_csv"
        assert path == expected_path
        assert layer is None
        options = json.loads(reader_options)
        assert options["header"] is True
        assert list(options["columns"]) == EXPECTED_COLUMNS
        assert options["columns"]["BaseDateTime"] == "TIMESTAMP"
