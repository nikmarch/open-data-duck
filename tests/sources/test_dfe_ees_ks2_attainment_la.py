from __future__ import annotations

import json
import re
from pathlib import Path

import duckdb

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "dfe.ees.ks2-attainment-la"
NAMESPACE = "odd.dfe.latest"
REF = f"{NAMESPACE}.ks2_attainment_la"
DATA_SET_ID = "c62e9901-7b35-7272-9fd1-30ab9a527e10"
META_URL = f"https://api.education.gov.uk/statistics/v1/data-sets/{DATA_SET_ID}"
CSV_TEMPLATE = f"{META_URL}/csv?dataSetVersion={{release}}"
PINNED_SETTING = "dfe_ks2_attainment_release"
SELECTED = (
    "SELECT time_period, la_name, new_la_code, eligible_pupil_count, "
    "expected_standard_pupil_percent, higher_standard_pupil_percent"
)
FILTER = (
    "WHERE geographic_level = 'Local authority' AND new_la_code = 'E09000007' "
    "AND subject = 'Reading, writing and maths'\n"
    "  AND sex = 'Total' AND young_carer = 'Total' AND establishment_type_group = 'All state funded'"
)
BLOCKED_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
    "getvariable", "current_setting", "duckdb_settings", "duckdb_secrets",
}
# Header of the version 2.0.1 CSV as served by the EES API on 2026-12-22 (63 columns).
CSV_COLUMNS = (
    "time_period,time_identifier,geographic_level,country_code,country_name,region_code,region_name,"
    "old_la_code,new_la_code,la_name,version,establishment_type_group,subject,sex,young_carer,"
    "establishment_count,eligible_pupil_count,expected_standard_pupil_count,higher_standard_pupil_count,"
    "not_meeting_pupil_count,working_below_pupil_count,absent_pupil_count,unable_to_access_arrived_pupil_count,"
    "unable_to_access_pupil_count,scaled_scores_eligible_pupil_count,scaled_scores_total,"
    "progress_measure_eligible_pupil_count,progress_measure_total_score,pre_ks_std_6_pupil_count,"
    "pre_ks_std_5_pupil_count,pre_ks_std_4_pupil_count,pre_ks_std_3_pupil_count,pre_ks_std_2_pupil_count,"
    "pre_ks_std_1_pupil_count,below_interim_pre_ks_std_pupil_count,"
    "engagement_model_or_below_pre_ks_std_pupil_count,working_towards_pupil_count,"
    "growing_dev_of_expected_std_pupil_count,early_dev_of_expected_std_pupil_count,"
    "foundations_of_expected_std_pupil_count,disapplied_pupil_count,expected_standard_pupil_percent,"
    "higher_standard_pupil_percent,not_meeting_pupil_percent,working_below_pupil_percent,absent_pupil_percent,"
    "unable_to_access_arrived_pupil_percent,unable_to_access_pupil_percent,average_scaled_score,"
    "progress_measure_score,pre_ks_std_6_pupil_percent,pre_ks_std_5_pupil_percent,pre_ks_std_4_pupil_percent,"
    "pre_ks_std_3_pupil_percent,pre_ks_std_2_pupil_percent,pre_ks_std_1_pupil_percent,"
    "engagement_model_or_below_pre_ks_std_pupil_percent,below_interim_pre_ks_std_pupil_percent,"
    "working_towards_pupil_percent,growing_dev_of_expected_std_pupil_percent,"
    "early_dev_of_expected_std_pupil_percent,foundations_of_expected_std_pupil_percent,disapplied_pupil_percent"
).split(",")


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def test_dfe_ks2_is_an_ogl_get_only_gzip_csv_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert "open-government-licence/version/3" in source["license_url"]
    assert "Open Government Licence v3.0" in source["attribution"]
    assert "Department for Education" in source["attribution"]
    assert DATA_SET_ID in source["attribution"]
    assert source["discovery"]["namespace"] == NAMESPACE
    assert [table["id"] for table in source["tables"]] == ["ks2_attainment_la"]
    for legacy_field in ("duckdb", "description", "homepage", "ai", "tags", "topics"):
        assert legacy_field not in source


def test_dfe_ks2_validation_pair_pins_version_and_forces_download() -> None:
    table = _source()["tables"][0]
    [validation] = table["validations"]

    assert table["ref"] == REF
    assert validation["id"] == REF
    assert validation["release"] == "latest"
    assert validation["source_release"] == "2.0.1"
    assert validation["compare"] == "exact"
    assert validation["order_by"] == ["time_period"]
    assert validation["limit"] == 10
    direct_url = CSV_TEMPLATE.format(release="2.0.1")
    assert f"read_csv_auto('{direct_url}', compression = 'gzip')" in validation["direct_sql"]
    assert "odd." not in validation["direct_sql"]
    assert f"FROM {REF}" in validation["odd_sql"]
    assert "read_csv" not in validation["odd_sql"]
    assert f"SET VARIABLE {PINNED_SETTING} = '2.0.1';" in validation["odd_sql"]
    # The API answers HEAD with 404: the direct control sets force_download, the facade gets
    # it from discovery.force_download (#1434).
    assert "SET force_download = true;" in validation["direct_sql"]
    assert "force_download" not in validation["odd_sql"]
    for sql in (validation["direct_sql"], validation["odd_sql"]):
        assert SELECTED in sql
        assert FILTER in sql
        assert "ORDER BY time_period" in sql
        assert "LIMIT 10" in sql


def test_dfe_ks2_release_resolves_latest_version_from_data_set_metadata() -> None:
    source = _source()
    release = source["release"]
    assert release["latest"]["url"] == META_URL
    assert f"read_json_auto('{META_URL}')" in release["latest"]["resolve_sql"]
    assert "latestVersion.version AS release" in release["latest"]["resolve_sql"]
    assert release["pinned"] == {"duckdb_setting": PINNED_SETTING, "example": "2.0.1"}
    # resolve_sql runs on ODD's discovery connection, which must force_download
    # because the metadata endpoint also 404s on HEAD; the same flag covers the facade read.
    assert source["discovery"]["force_download"] is True


def test_dfe_ks2_resolver_reads_latest_version_from_fixture(tmp_path: Path) -> None:
    resolve_sql = _source()["release"]["latest"]["resolve_sql"].rstrip().rstrip(";")
    fixture = tmp_path / "data-set.json"
    fixture.write_text(
        json.dumps(
            {
                "id": DATA_SET_ID,
                "title": "Attainment by region and local authority",
                "latestVersion": {"version": "2.0.1", "published": "2026-12-18T14:03:21+00:00", "totalResults": 44154},
            }
        ),
        encoding="utf-8",
    )
    offline_sql = resolve_sql.replace(META_URL, str(fixture))
    assert offline_sql != resolve_sql
    assert duckdb.connect().execute(offline_sql).fetchall() == [("2.0.1",)]


def test_dfe_ks2_discovery_is_safe_and_templated_on_release() -> None:
    source = _source()
    discover_sql = source["discovery"]["discover_sql"]
    resolve_sql = source["release"]["latest"]["resolve_sql"]

    for sql in (discover_sql, resolve_sql):
        tokens = set(re.findall(r"[A-Za-z0-9_]+", sql.lower()))
        assert not tokens & BLOCKED_TOKENS
        assert sql.count(";") == 1

    rows = duckdb.connect().execute(discover_sql.rstrip().rstrip(";")).fetchall()
    assert rows == [("ks2_attainment_la", "read_csv_auto", CSV_TEMPLATE, None, '{"compression":"gzip"}')]
    assert json.loads(rows[0][4]) == {"compression": "gzip"}


def test_dfe_ks2_discovery_reads_gzip_csv_fixture(tmp_path: Path) -> None:
    import csv
    import gzip
    import io

    fixture = tmp_path / "ks2.csv.gz"
    row = {column: "z" for column in CSV_COLUMNS}
    row.update(
        {
            "time_period": "202425",
            "time_identifier": "Academic year",
            "geographic_level": "Local authority",
            "country_code": "E92000001",
            "country_name": "England",
            "region_code": "E12000007",
            "region_name": "London",
            "old_la_code": "202",
            "new_la_code": "E09000007",
            "la_name": "Camden",
            "version": "Final",
            "establishment_type_group": "All state funded",
            "subject": "Reading, writing and maths",
            "sex": "Total",
            "young_carer": "Total",
            "eligible_pupil_count": "1292",
            "expected_standard_pupil_percent": "73",
            "higher_standard_pupil_percent": "15",
        }
    )
    buffer = io.StringIO()
    writer = csv.DictWriter(buffer, fieldnames=CSV_COLUMNS, lineterminator="\n")
    writer.writeheader()
    # 2019/20 had no key stage 2 tests (COVID-19): every measure is the GSS
    # suppression symbol 'x', which is what makes the measure columns VARCHAR.
    suppressed = dict(row, time_period="201920", eligible_pupil_count="x")
    suppressed.update({column: "x" for column in CSV_COLUMNS if column.endswith("_percent")})
    writer.writerow(suppressed)
    writer.writerow(row)
    fixture.write_bytes(gzip.compress(buffer.getvalue().encode()))

    [(_, reader, path, _, options)] = duckdb.connect().execute(
        _source()["discovery"]["discover_sql"].rstrip().rstrip(";")
    ).fetchall()
    assert path == CSV_TEMPLATE
    compression = json.loads(options)["compression"]
    assert compression == "gzip"
    result = duckdb.connect().execute(
        f"{SELECTED} FROM {reader}(?, compression = '{compression}') {FILTER} ORDER BY time_period",
        [str(fixture)],
    ).fetchall()
    assert result == [
        (201920, "Camden", "E09000007", "x", "x", "x"),
        (202425, "Camden", "E09000007", "1292", "73", "15"),
    ]


def test_dfe_ks2_metadata_covers_caveats() -> None:
    table = _source()["tables"][0]
    hints = table["columns_hint"]
    warnings = "\n".join(table["warnings"])

    assert set(hints) <= set(CSV_COLUMNS)
    for column in (
        "time_period",
        "geographic_level",
        "new_la_code",
        "la_name",
        "subject",
        "sex",
        "young_carer",
        "eligible_pupil_count",
        "expected_standard_pupil_percent",
        "higher_standard_pupil_percent",
        "average_scaled_score",
        "progress_measure_score",
    ):
        assert column in hints
    assert "TRY_CAST" in hints["expected_standard_pupil_percent"]
    for fragment in (
        "downloaded on every query",
        "'x'",
        "'c'",
        "'z'",
        "TRY_CAST",
        "sex = 'Total' AND young_carer = 'Total'",
        PINNED_SETTING,
        "England only",
        "Open Government Licence v3.0",
    ):
        assert fragment in warnings
    for item in table["warnings"] + table["ask_for"]:
        assert isinstance(item, str)
