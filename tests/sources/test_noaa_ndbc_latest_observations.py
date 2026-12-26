from __future__ import annotations

import re
from datetime import datetime
from pathlib import Path

import duckdb

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "noaa.ndbc.latest-observations"
NAMESPACE = "odd.noaa_ndbc.latest"
LATEST_URL = "https://www.ndbc.noaa.gov/data/latest_obs/latest_obs.txt"
REALTIME_BASE = "https://www.ndbc.noaa.gov/data/realtime2/"
BLOCKED_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
    "getvariable", "current_setting", "duckdb_settings", "duckdb_secrets",
}
LATEST_TEXT = """\
#STN       LAT      LON  YYYY MM DD hh mm WDIR WSPD   GST WVHT  DPD APD MWD   PRES  PTDY  ATMP  WTMP  DEWP  VIS   TIDE
#text      deg      deg   yr mo day hr mn degT  m/s   m/s   m   sec sec degT   hPa   hPa  degC  degC  degC  nmi     ft
46042    36.787 -122.408 2026 12 26 19 20 180  15.0  18.0  3.2  16  6.5 256 1020.3  +1.2  17.3  18.1  13.0  1.5  -0.31
62081    51.000  -13.550 2026 12 26 18 00  MM    MM    MM   MM  MM   MM  MM     MM    MM    MM  12.2    MM   MM     MM
"""
REALTIME_TEXT = """\
#YY  MM DD hh mm WDIR WSPD GST  WVHT   DPD   APD MWD   PRES  ATMP  WTMP  DEWP  VIS PTDY  TIDE
#yr  mo dy hr mn degT m/s  m/s     m   sec   sec degT   hPa  degC  degC  degC  nmi  hPa    ft
2026 12 26 19 20 180 15.0 18.0   3.2    16   6.5 256 1020.3  17.3  18.1  13.0  1.5 +1.2 -0.31
2026 12 26 19 10 180 14.0 19.0    MM    MM    MM  MM 1020.4  17.3  18.2  13.0   MM   MM    MM
"""
MEASURES = {
    "wdir_degt": 180, "wspd_ms": 15.0, "gst_ms": 18.0, "wvht_m": 3.2, "dpd_s": 16.0, "apd_s": 6.5,
    "mwd_degt": 256, "pres_hpa": 1020.3, "ptdy_hpa": 1.2, "atmp_c": 17.3, "wtmp_c": 18.1,
    "dewp_c": 13.0, "vis_nmi": 1.5, "tide_ft": -0.31,
}


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _tables() -> dict[str, dict]:
    return {table["id"]: table for table in _source()["tables"]}


def _discovered(release: str) -> dict[str, str]:
    sql = _source()["discovery"]["discover_sql"].replace("{release}", release)
    rows = duckdb.connect().execute(sql).fetchall()
    assert {row[1] for row in rows} == {"sql"}
    return {row[0]: row[2] for row in rows}


def _read(sql: str) -> list[dict]:
    result = duckdb.connect().execute(sql)
    names = [column[0] for column in result.description]
    return [dict(zip(names, row)) for row in result.fetchall()]


def test_ndbc_is_a_keyless_public_domain_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["license_url"] == "https://www.weather.gov/disclaimer"
    assert "public domain" in source["attribution"]
    assert "endorsement" in source["attribution"]
    assert "auth" not in source
    assert source["geography"] == [{"level": "global"}]
    assert source["discovery"]["namespace"] == NAMESPACE
    assert source["release"]["pinned"]["duckdb_setting"] == "noaa_ndbc_stations"


def test_ndbc_discovery_has_no_blocked_tokens() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]
    assert not set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower())) & BLOCKED_TOKENS


def test_ndbc_station_selection_builds_one_clean_url_per_station() -> None:
    default = _discovered("46042")
    assert list(default) == ["latest_obs", "realtime2"]
    assert f"read_text('{LATEST_URL}')" in default["latest_obs"]
    assert f"read_text(['{REALTIME_BASE}46042.txt'])" in default["realtime2"]

    selected = _discovered("46042, fpsn7,../x")
    assert selected["latest_obs"] == default["latest_obs"]
    assert re.findall(r"realtime2/[^']*", selected["realtime2"]) == [
        "realtime2/46042.txt", "realtime2/FPSN7.txt", "realtime2/X.txt",
    ]


def test_ndbc_latest_obs_parses_every_column_and_missing_values(tmp_path: Path) -> None:
    path = tmp_path / "latest_obs.txt"
    path.write_text(LATEST_TEXT)
    rows = _read(_discovered("46042")["latest_obs"].replace(LATEST_URL, path.as_posix()))

    assert list(rows[0]) == list(_tables()["latest_obs"]["columns_hint"])
    assert rows[0] == {
        "station_id": "46042", "lat": 36.787, "lon": -122.408,
        "obs_time_utc": datetime(2026, 12, 26, 19, 20), **MEASURES,
    }
    assert rows[1]["wtmp_c"] == 12.2
    assert all(rows[1][column] is None for column in MEASURES if column != "wtmp_c")
    assert len(rows) == 2


def test_ndbc_realtime2_uses_its_own_column_order(tmp_path: Path) -> None:
    # realtime2 publishes PTDY after VIS, while latest_obs publishes it after PRES.
    for station in ("46042", "FPSN7"):
        (tmp_path / f"{station}.txt").write_text(REALTIME_TEXT)
    sql = _discovered("46042,FPSN7")["realtime2"].replace(REALTIME_BASE, f"{tmp_path.as_posix()}/")
    rows = _read(f"SELECT * FROM ({sql}) ORDER BY station_id, obs_time_utc DESC")

    assert list(rows[0]) == list(_tables()["realtime2"]["columns_hint"])
    assert [row["station_id"] for row in rows] == ["46042", "46042", "FPSN7", "FPSN7"]
    assert rows[0] == {"station_id": "46042", "obs_time_utc": datetime(2026, 12, 26, 19, 20), **MEASURES}
    assert rows[1]["wvht_m"] is None
    assert rows[1]["ptdy_hpa"] is None


def test_ndbc_validation_pairs_match_their_tables() -> None:
    for table_id, table in _tables().items():
        (validation,) = table["validations"]
        assert table["ref"] == validation["id"] == f"{NAMESPACE}.{table_id}"
        assert validation["compare"] == "exact"
        assert f"FROM {table['ref']}\n" in validation["odd_sql"]
        assert "read_text" not in validation["odd_sql"]
