from __future__ import annotations

import gzip
import json
import re
from pathlib import Path

import duckdb
import pytest

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "dfe.ees.pupil-absence"
NAMESPACE = "odd.dfe.latest"
API = "https://api.education.gov.uk/statistics/v1/data-sets"
DATA_SETS = {
    "persistent_severe_absence": "019d209c-08dc-74b6-9edb-52d521406fcf",
    "absence_sessions_by_reason": "019d209b-b031-7497-8205-af255b581d91",
}
PINNED_SETTING = "dfe_pupil_absence_release"
GEOGRAPHY_COLUMNS = [
    "time_period", "time_identifier", "geographic_level", "country_code", "country_name", "region_code",
    "region_name", "old_la_code", "new_la_code", "la_name", "phase_type_grouping",
]
# Headers of the version 1.0 CSVs as served by the EES API on 2026-12-30.
CSV_COLUMNS = {
    "persistent_severe_absence": GEOGRAPHY_COLUMNS + ["absence_type", "enrolment_count", "enrolment_percent"],
    "absence_sessions_by_reason": GEOGRAPHY_COLUMNS
    + ["attendance_status", "attendance_type", "attendance_reason", "session_count", "session_percent"],
}
NATIONAL = '202425,"Academic year","National","E92000001","England","","","","","","Total",'
MANCHESTER = (
    '202425,"Academic year","Local authority","E92000001","England","E12000002","North West",'
    '"352","E08000003","Manchester","State-funded primary",'
)
FIXTURE_ROWS = {
    "persistent_severe_absence": [
        MANCHESTER + '"Total pupils","44421","z"',
        MANCHESTER + '"Persistent absence","6854","15.42964"',
        NATIONAL + '"Persistent absence","1340437","18.14307"',
    ],
    "absence_sessions_by_reason": [
        NATIONAL + '"Possible sessions","All possible sessions","All possible sessions","2604665903","z"',
        # 'z' (reason not in use that year) is what makes session_count VARCHAR.
        NATIONAL + '"Absence","Authorised","Authorised holiday (h)","z","z"',
        NATIONAL + '"Absence","Unauthorised","Unauthorised holiday (g)","12594922","0.483552305"',
        NATIONAL + '"Absence","Unauthorised","All unauthorised","59947631","2.30155"',
    ],
}
EXPECTED = {
    "persistent_severe_absence": [
        (202425, "Manchester", "State-funded primary", "Persistent absence", 6854, "15.42964"),
        (202425, "Manchester", "State-funded primary", "Total pupils", 44421, "z"),
    ],
    "absence_sessions_by_reason": [
        (202425, "Total", "All unauthorised", "59947631", "2.30155"),
        (202425, "Total", "Unauthorised holiday (g)", "12594922", "0.483552305"),
    ],
}


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _table(table_id: str) -> dict:
    return next(table for table in _source()["tables"] if table["id"] == table_id)


def _discovered() -> dict[str, tuple]:
    sql = _source()["discovery"]["discover_sql"].rstrip().rstrip(";")
    return {row[0]: row[1:] for row in duckdb.connect().execute(sql).fetchall()}


def test_dfe_absence_is_an_ogl_get_only_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["categories"] == ["education"]
    assert source["geography"] == [{"level": "state", "code": "GB-ENG"}]
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert "open-government-licence/version/3" in source["license_url"]
    assert "Open Government Licence v3.0" in source["attribution"]
    assert "Department for Education" in source["attribution"]
    assert source["discovery"]["namespace"] == NAMESPACE
    # The API answers HEAD with 404, for the metadata as well as the CSV.
    assert source["discovery"]["force_download"] is True
    assert source["release"]["pinned"] == {"duckdb_setting": PINNED_SETTING, "example": "1.0"}
    assert [table["id"] for table in source["tables"]] == list(DATA_SETS)


@pytest.mark.parametrize("table_id", DATA_SETS)
def test_dfe_absence_discovery_and_validation_read_the_same_file(table_id: str) -> None:
    path = f"{API}/{DATA_SETS[table_id]}/csv?dataSetVersion={{release}}"
    assert _discovered()[table_id] == ("read_csv_auto", path, None, '{"compression":"gzip"}')

    table = _table(table_id)
    [validation] = table["validations"]
    assert table["ref"] == validation["id"] == f"{NAMESPACE}.{table_id}"
    assert validation["source_release"] == "1.0"
    assert validation["compare"] == "exact"
    direct, facade = validation["direct_sql"], validation["odd_sql"]
    assert f"read_csv_auto('{path.format(release='1.0')}', compression = 'gzip')" in direct
    assert "SET force_download = true;" in direct
    assert "odd." not in direct
    assert f"FROM {table['ref']}\n" in facade
    assert f"SET VARIABLE {PINNED_SETTING} = '1.0';" in facade
    assert "force_download" not in facade
    # Same filter, order and limit on both sides.
    assert direct[direct.index("WHERE"):] == facade[facade.index("WHERE"):]


@pytest.mark.parametrize("table_id", DATA_SETS)
def test_dfe_absence_validation_query_runs_on_gzip_fixture(table_id: str, tmp_path: Path) -> None:
    fixture = tmp_path / "absence.csv.gz"
    header = ",".join(f'"{column}"' for column in CSV_COLUMNS[table_id])
    fixture.write_bytes(gzip.compress("\r\n".join([header, *FIXTURE_ROWS[table_id], ""]).encode()))

    direct = _table(table_id)["validations"][0]["direct_sql"]
    query = direct[direct.index("SELECT"):]
    offline = re.sub(r"https://[^']+", str(fixture), query)
    assert offline != query
    assert duckdb.connect().execute(offline).fetchall() == EXPECTED[table_id]


@pytest.mark.parametrize(
    ("versions", "expected"),
    [
        (("1.0", "1.0"), "1.0"),
        # Versions apart: the encoded API wildcard returns the newest of each data set.
        (("1.0", "1.1"), "%2A"),
        (("2.0", "1.0"), "%2A"),
    ],
)
def test_dfe_absence_release_covers_both_data_sets(versions: tuple[str, str], expected: str, tmp_path: Path) -> None:
    offline = _source()["release"]["latest"]["resolve_sql"].rstrip().rstrip(";")
    for data_set_id, version in zip(DATA_SETS.values(), versions, strict=True):
        fixture = tmp_path / f"{data_set_id}.json"
        fixture.write_text(json.dumps({"id": data_set_id, "latestVersion": {"version": version}}), encoding="utf-8")
        assert f"{API}/{data_set_id}'" in offline
        offline = offline.replace(f"{API}/{data_set_id}", str(fixture))
    assert duckdb.connect().execute(offline).fetchall() == [(expected,)]


@pytest.mark.parametrize("table_id", DATA_SETS)
def test_dfe_absence_metadata_covers_caveats(table_id: str) -> None:
    table = _table(table_id)
    hints = table["columns_hint"]
    warnings = "\n".join(table["warnings"])

    assert list(hints) == CSV_COLUMNS[table_id]
    percent = "enrolment_percent" if table_id == "persistent_severe_absence" else "session_percent"
    assert "'z'" in hints[percent]
    assert "TRY_CAST" in hints[percent]
    for fragment in ("downloaded on every query", "geographic_level", "2019/20", "2012/13", PINNED_SETTING, "England only"):
        assert fragment in warnings
    if table_id == "absence_sessions_by_reason":
        assert "never sum over attendance_reason" in warnings
