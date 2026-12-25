from __future__ import annotations

import json
import re
from datetime import date, datetime
from pathlib import Path

import duckdb

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
STATIONS_URL = "https://www.pegelonline.wsv.de/webservices/rest-api/v2/stations.json"
URLS = {
    "stations": STATIONS_URL,
    "current_measurements": f"{STATIONS_URL}?includeTimeseries=true&includeCurrentMeasurement=true",
}
# Native ValidateSourceControlledSql tokenizes on non-alphanumerics and rejects these.
BLOCKED_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
    "getvariable", "current_setting", "duckdb_settings", "duckdb_secrets",
}
KAUB = {
    "uuid": "1d26e504-7f9e-480a-b52c-5932be6549ab",
    "number": "25900700",
    "shortname": "KAUB",
    "longname": "KAUB",
    "km": 546.23,
    "agency": "STANDORT BINGEN",
    "longitude": 7.764967,
    "latitude": 50.085433,
    "water": {"shortname": "RHEIN", "longname": "RHEIN"},
}
SERIES = [
    {
        "shortname": "W",
        "longname": "WASSERSTAND ROHDATEN",
        "unit": "cm",
        "equidistance": 15,
        "currentMeasurement": {
            "timestamp": "2026-12-25T00:30:00+01:00",
            "value": 137.0,
            "stateMnwMhw": "normal",
            "stateNswHsw": "normal",
        },
        "gaugeZero": {"unit": "m. ü. NHN", "value": 67.669, "validFrom": "2019-11-01"},
    },
    # The API leaves out empty fields: no states and no gauge zero here.
    {
        "shortname": "Q",
        "longname": "ABFLUSS_ROHDATEN",
        "unit": "m³/s",
        "equidistance": 15,
        "currentMeasurement": {"timestamp": "2026-07-01T00:30:00+02:00", "value": 1090.0},
        "comment": {"shortDescription": "Ausfall", "longDescription": "Ausfall seit Juli"},
    },
]


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == "wsv.pegelonline")


def _paths() -> dict[str, str]:
    rows = duckdb.connect().execute(_source()["discovery"]["discover_sql"]).fetchall()
    assert {reader for _, reader, _ in rows} == {"sql"}
    return {name: path for name, _, path in rows}


def _read(table_id: str, fixture: Path) -> list[dict]:
    result = duckdb.connect().execute(re.sub(r"https://[^']+", fixture.as_posix(), _paths()[table_id]))
    columns = [column[0] for column in result.description]
    table = next(table for table in _source()["tables"] if table["id"] == table_id)
    assert columns == list(table["columns_hint"])
    return [dict(zip(columns, row)) for row in result.fetchall()]


def test_license_and_tables() -> None:
    source = _source()
    assert source["status"] == "candidate"
    assert source["license_url"] == "https://www.pegelonline.wsv.de/gast/nutzungsbedingungen"
    assert "DL-DE->Zero-2.0" in source["attribution"]
    assert {table["id"]: table["ref"] for table in source["tables"]} == {
        name: f"odd.wsv_pegelonline.latest.{name}" for name in URLS
    }


def test_source_controlled_sql_passes_the_native_rules() -> None:
    sql = _source()["discovery"]["discover_sql"]
    assert sql.count(";") == 1
    assert not set(re.findall(r"[A-Za-z0-9_]+", sql.lower())) & BLOCKED_TOKENS


def test_each_table_reads_its_url() -> None:
    paths = _paths()
    assert set(paths) == set(URLS)
    for name, url in URLS.items():
        assert re.findall(r"https://[^']+", paths[name]) == [url]


def test_stations_keep_the_published_columns(tmp_path: Path) -> None:
    fixture = tmp_path / "stations.json"
    without_position = {key: value for key, value in KAUB.items() if key not in ("longitude", "latitude", "km")}
    fixture.write_text(json.dumps([KAUB, without_position]), encoding="utf-8")
    assert _read("stations", fixture) == [
        KAUB,
        KAUB | {"longitude": None, "latitude": None, "km": None},
    ]


def test_current_measurements_have_one_row_per_series_in_utc(tmp_path: Path) -> None:
    fixture = tmp_path / "measurements.json"
    fixture.write_text(json.dumps([KAUB | {"timeseries": SERIES}]), encoding="utf-8")
    level, discharge = _read("current_measurements", fixture)
    assert level == {
        "station_uuid": KAUB["uuid"],
        "station": "KAUB",
        "water_name": "RHEIN",
        "parameter": "W",
        "parameter_name": "WASSERSTAND ROHDATEN",
        "unit": "cm",
        "value": 137.0,
        "measured_at": datetime(2026, 12, 24, 23, 30),
        "interval_minutes": 15,
        "state_mnw_mhw": "normal",
        "state_nsw_hsw": "normal",
        "gauge_zero": 67.669,
        "gauge_zero_unit": "m. ü. NHN",
        "gauge_zero_valid_from": date(2019, 11, 1),
        "comment": None,
    }
    assert (discharge["parameter"], discharge["unit"], discharge["value"]) == ("Q", "m³/s", 1090.0)
    assert discharge["measured_at"] == datetime(2026, 6, 30, 22, 30)
    assert discharge["state_mnw_mhw"] is None
    assert discharge["gauge_zero"] is None
    assert discharge["comment"] == "Ausfall seit Juli"


def test_validations_do_not_compare_live_values() -> None:
    for table in _source()["tables"]:
        (validation,) = table["validations"]
        assert URLS[table["id"]] in validation["direct_sql"]
        assert f"FROM {table['ref']}\n" in validation["odd_sql"]
        for sql in (validation["direct_sql"], validation["odd_sql"]):
            assert not re.search(r"\b(value|measured_at|currentMeasurement)\b", sql)
