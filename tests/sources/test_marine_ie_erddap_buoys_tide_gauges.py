from __future__ import annotations

import re
from datetime import date, timedelta
from pathlib import Path

import duckdb
import pytest

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "marine_ie.erddap.buoys-tide-gauges"
NAMESPACE = "odd.marine_ie.latest"
BUOYS = "weather_buoy_observations"
GAUGES = "tide_gauge_water_levels"
SAMPLES = {
    BUOYS: """\
station_id,CallSign,time (UTC),longitude (degrees_east),latitude (degrees_north),AtmosphericPressure (millibars),WindDirection (degrees true),WindSpeed (knots),Gust (knots),WaveHeight (meters),WavePeriod (seconds),MeanWaveDirection (degrees_true),Hmax (meters),AirTemperature (degrees_C),DewPoint (degrees_C),SeaTemperature (degrees_C),salinity (dimensionless),RelativeHumidity (percent),SprTp (degrees),ThTp (degrees_true),Tp (seconds),QC_Flag
M6,62095,2026-11-01T00:00:00Z,-15.88135,53.07482,1038.464,287.0,6.375,10.588,2.695,8.555,291.0,4.844,11.875,NaN,13.445,35.5265,61.133,84.375,303.75,13.359,0
Belmullet-AMETS,Belmullet,2011-04-07T18:00:00Z,-10.14221,54.2659,1030.313,255.0,17.304,25.957,3.984,9.375,291.0,5.313,15.61,NaN,9.727,NaN,82.07,31.992,305.156,14.648,1
""",
    GAUGES: """\
station_id,time (UTC),longitude (degrees_east),latitude (degrees_north),Water_Level_LAT (metres),Water_Level_OD_Malin (metres),QC_Flag
Dublin Port,2026-11-01T00:00:00Z,-6.2217,53.3457,2.081,-0.377,0
Howth Water Level 2,2026-11-01T00:00:00Z,-6.06809,53.391335,NaN,-0.4,0
""",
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


def _url(path_sql: str) -> str:
    (url,) = re.findall(r"https://[^']+", path_sql)
    return url


def test_license_and_attribution() -> None:
    source = _source()
    assert source["status"] == "candidate"
    assert source["license_url"] == "https://creativecommons.org/licenses/by/4.0/legalcode"
    assert "Marine Institute" in source["attribution"]
    assert "CC BY 4.0" in source["attribution"]
    assert "auth" not in source
    assert source["discovery"]["namespace"] == NAMESPACE


def test_default_window_is_eight_utc_days() -> None:
    (release,) = duckdb.connect().execute(_source()["release"]["latest"]["resolve_sql"]).fetchone()
    first, last = (date.fromisoformat(day) for day in release.split("/"))
    assert last - first == timedelta(days=7)


@pytest.mark.parametrize(
    ("release", "time_filter"),
    [
        ("2026-11-01/2026-11-30", "&time%3E=2026-11-01T00:00:00Z&time%3C2026-12-01T00:00:00Z"),
        ("2026-12-31", "&time%3E=2026-12-31T00:00:00Z&time%3C2027-01-01T00:00:00Z"),
    ],
)
def test_every_table_is_bounded_by_the_selected_days(release: str, time_filter: str) -> None:
    discovered = _discovered(release)
    assert list(discovered) == [BUOYS, GAUGES]
    for sql in discovered.values():
        assert _url(sql).endswith(f",QC_Flag{time_filter}")


@pytest.mark.parametrize("release", ["", "2026-13-01", "2026-11-01&station_id=x"])
def test_invalid_dates_never_reach_the_url(release: str) -> None:
    with pytest.raises(duckdb.ConversionException):
        _discovered(release)


@pytest.mark.parametrize("table_id", [BUOYS, GAUGES])
def test_columns_line_up_with_the_requested_variables(table_id: str, tmp_path: Path) -> None:
    sql = _discovered("2026-11-01")[table_id]
    header = SAMPLES[table_id].splitlines()[0].split(",")
    requested = _url(sql).split("?")[1].split("&")[0].split(",")
    assert [name.split(" ")[0] for name in header] == requested

    path = tmp_path / "sample.csv"
    path.write_text(SAMPLES[table_id])
    local = sql.replace(_url(sql), path.as_posix())
    connection = duckdb.connect()
    described = connection.execute(f"DESCRIBE {local}").fetchall()
    hints = _tables()[table_id]["columns_hint"]
    types = {"TIMESTAMP WITH TIME ZONE": "TIMESTAMPTZ"}
    assert [(name, types.get(kind, kind)) for name, kind, *_ in described] == [
        (name, hint.split()[0]) for name, hint in hints.items()
    ]

    if table_id == BUOYS:
        query = "station_id, call_sign, epoch(time)::BIGINT, wave_height_m, dew_point_c, sea_temperature_c, qc_flag"
        expected = [
            ("Belmullet-AMETS", "Belmullet", 1302199200, 3.984, None, 9.727, 1),
            ("M6", "62095", 1793491200, 2.695, None, 13.445, 0),
        ]
    else:
        query = "station_id, epoch(time)::BIGINT, water_level_lat_m, water_level_od_malin_m, qc_flag"
        expected = [
            ("Dublin Port", 1793491200, 2.081, -0.377, 0),
            ("Howth Water Level 2", 1793491200, None, -0.4, 0),
        ]
    assert connection.execute(f"SELECT {query} FROM ({local}) ORDER BY station_id").fetchall() == expected


def test_warnings_cover_dates_faults_and_quality_flags() -> None:
    for table in _tables().values():
        warnings = " ".join(table["warnings"])
        assert "SET VARIABLE marine_ie_dates" in warnings
        assert "HTTP 404" in warnings
        assert "qc_flag = 1 returns nothing" in warnings
    gauges = " ".join(_tables()[GAUGES]["warnings"])
    assert "water_level_od_malin_m BETWEEN -5 AND 5" in gauges
    assert "HTTP 504" in gauges
    assert "Do not mix the two datums" in gauges


def test_validation_pairs_pin_the_same_day() -> None:
    for table_id, table in _tables().items():
        (validation,) = table["validations"]
        assert table["ref"] == validation["id"] == f"{NAMESPACE}.{table_id}"
        assert validation["compare"] == "exact"
        assert validation["source_release"] == "2026-12-01"
        assert "SET VARIABLE marine_ie_dates = '2026-12-01'" in validation["odd_sql"]
        assert "time%3E=2026-12-01T00:00:00Z" in validation["direct_sql"]
        assert table["rows_estimate"] > 0
