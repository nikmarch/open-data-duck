from __future__ import annotations

import json
import re
from datetime import datetime
from pathlib import Path

import duckdb

from odd.registry import load_registry
from odd.source_sql_policy import check_source_sql


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "bnetza.smard"
NAMESPACE = "odd.bnetza_smard.latest"
CHART_DATA = "https://www.smard.de/app/chart_data"
INDEX_URL = f"{CHART_DATA}/410/DE/index_hour.json"
RELEASE = "2025-12-22"
# Monday 2025-12-22 00:00 CET = 2025-12-21 23:00 UTC, as SMARD names the week file.
WEEK_MS = 1766358000000
GENERATION_FILTERS = {
    "1223": "lignite",
    "1225": "wind_offshore",
    "1226": "hydro",
    "1227": "other_conventional",
    "1228": "other_renewable",
    "4066": "biomass",
    "4067": "wind_onshore",
    "4068": "photovoltaics",
    "4069": "hard_coal",
    "4070": "pumped_storage",
    "4071": "natural_gas",
}
# Native ValidateSourceControlledSql tokenizes on non-alphanumerics and rejects these.
BLOCKED_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
    "getvariable", "current_setting", "duckdb_settings", "duckdb_secrets",
}
# Week starts as SMARD lists them: local midnight on Monday, in CET (winter) and CEST (summer).
INDEX = [
    1419807600000,  # 2014-12-28 23:00 UTC -> Monday 2014-12-29 CET
    1743372000000,  # 2025-03-30 22:00 UTC -> Monday 2025-03-31 CEST (clock-change week)
    1761519600000,  # 2025-10-26 23:00 UTC -> Monday 2025-10-27 CET (clock-change week)
    WEEK_MS,
    1797807600000,  # 2026-12-20 23:00 UTC -> Monday 2026-12-21 CET
]


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _tables() -> dict[str, dict]:
    return {table["id"]: table for table in _source()["tables"]}


def _with_local_index(sql: str, index: Path) -> str:
    assert sql.count(INDEX_URL) == 1
    return sql.replace(INDEX_URL, index.as_posix())


def _write_index(tmp_path: Path) -> Path:
    index = tmp_path / "index_hour.json"
    index.write_text(json.dumps({"timestamps": INDEX}), encoding="utf-8")
    return index


def _discovery_rows(release: str, index: Path) -> dict[str, str]:
    sql = _with_local_index(_source()["discovery"]["discover_sql"], index).replace("{release}", release)
    rows = duckdb.connect().execute(sql).fetchall()
    assert {reader for _, reader, _ in rows} <= {"sql"}
    return {name: path for name, _, path in rows}


def _write_week_file(directory: Path, filter_id: str, series: list[list]) -> None:
    (directory / f"{filter_id}_DE_hour_{WEEK_MS}.json").write_text(
        json.dumps({"meta_data": {"version": 1, "created": WEEK_MS}, "series": series}), encoding="utf-8"
    )


def test_smard_is_a_cc_by_weekly_release_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["categories"] == ["energy"]
    assert source["geography"] == [{"level": "country", "code": "DE"}]
    assert source["license_url"] == "https://www.smard.de/en/datennutzung"
    assert "Bundesnetzagentur | SMARD.de" in source["attribution"]
    assert "CC BY 4.0" in source["attribution"]
    # Wholesale prices are under a separate licensing review on SMARD; say so and keep them out.
    assert "HEDWIG" in source["attribution"]
    assert "4169" not in source["discovery"]["discover_sql"]
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["discovery"]["namespace"] == NAMESPACE
    assert source["release"]["pinned"] == {"duckdb_setting": "bnetza_smard_release", "example": RELEASE}
    assert source["release"]["latest"]["url"] == INDEX_URL
    assert {table["id"]: table["ref"] for table in source["tables"]} == {
        "generation_hourly": f"{NAMESPACE}.generation_hourly",
        "load_hourly": f"{NAMESPACE}.load_hourly",
    }


def test_source_controlled_sql_passes_the_native_rules(tmp_path: Path) -> None:
    source = _source()
    for sql in (source["release"]["latest"]["resolve_sql"], source["discovery"]["discover_sql"]):
        assert sql.count(";") == 0
        assert not set(re.findall(r"[A-Za-z0-9_]+", sql.lower())) & BLOCKED_TOKENS
    for path in _discovery_rows(RELEASE, _write_index(tmp_path)).values():
        assert ";" not in path
        assert not set(re.findall(r"[A-Za-z0-9_]+", path.lower())) & BLOCKED_TOKENS
        # The table SQL must pass the source SQL boundary on its own (odd validate stops at the
        # network-reading discover_sql and never sees the returned paths).
        assert check_source_sql(SOURCE_ID, path) is True


def test_release_is_the_monday_of_the_newest_week_in_either_clock_time(tmp_path: Path) -> None:
    index = _write_index(tmp_path)
    resolve_sql = _with_local_index(_source()["release"]["latest"]["resolve_sql"], index)
    assert duckdb.connect().execute(resolve_sql).fetchone() == ("2026-12-21",)

    # Every listed week start maps to a Monday date, in winter and in summer time.
    mondays = duckdb.connect().execute(
        "SELECT CAST(make_timestamp(CAST(ts AS BIGINT) * 1000) + INTERVAL 2 HOUR AS DATE) "
        "FROM (SELECT unnest(timestamps) AS ts FROM read_json(?))",
        [index.as_posix()],
    ).fetchall()
    assert [m.isoformat() for (m,) in mondays] == ["2014-12-29", "2025-03-31", "2025-10-27", RELEASE, "2026-12-21"]
    assert all(m.isoweekday() == 1 for (m,) in mondays)


def test_discovery_builds_the_week_files_from_the_release(tmp_path: Path) -> None:
    paths = _discovery_rows(RELEASE, _write_index(tmp_path))
    assert set(paths) == {"generation_hourly", "load_hourly"}

    generation_urls = re.findall(r"https://[^']+", paths["generation_hourly"])
    assert generation_urls == [f"{CHART_DATA}/"]  # built with || from the filter list
    assert f"_DE_hour_{WEEK_MS}.json" in paths["generation_hourly"]
    for filter_id in GENERATION_FILTERS:
        assert f"'{filter_id}'" in paths["generation_hourly"]
    assert "'1224'" not in paths["generation_hourly"]  # nuclear has no files after January 2024

    assert re.findall(r"https://[^']+", paths["load_hourly"]) == [f"{CHART_DATA}/410/DE/410_DE_hour_{WEEK_MS}.json"]

    # A week that is not in the index discovers nothing instead of guessing a URL.
    assert _discovery_rows("2025-12-23", _write_index(tmp_path)) == {}


def test_generation_stacks_one_file_per_technology(tmp_path: Path) -> None:
    index = _write_index(tmp_path)
    week = tmp_path / "week"
    week.mkdir()
    noon = 1766404800000  # 2025-12-22 12:00 UTC
    for filter_id in GENERATION_FILTERS:
        _write_week_file(week, filter_id, [[WEEK_MS, float(filter_id)], [noon, float(filter_id) + 0.5], [noon + 3600000, None]])
    sql = _discovery_rows(RELEASE, index)["generation_hourly"].replace(f"{CHART_DATA}/' || f || '/DE/'", f"{week.as_posix()}/'")
    result = duckdb.connect().execute(sql)
    assert [column[0] for column in result.description] == list(_tables()["generation_hourly"]["columns_hint"])
    rows = result.fetchall()
    assert len(rows) == 3 * len(GENERATION_FILTERS)
    by_filter = {(row[0], row[2]): row for row in rows}
    for filter_id, technology in GENERATION_FILTERS.items():
        assert by_filter[(filter_id, datetime(2025, 12, 21, 23, 0))] == (filter_id, technology, datetime(2025, 12, 21, 23, 0), float(filter_id))
        assert by_filter[(filter_id, datetime(2025, 12, 22, 12, 0))][3] == float(filter_id) + 0.5
        assert by_filter[(filter_id, datetime(2025, 12, 22, 13, 0))][3] is None


def test_load_reads_the_week_file_in_utc(tmp_path: Path) -> None:
    index = _write_index(tmp_path)
    week = tmp_path / "week"
    week.mkdir()
    _write_week_file(week, "410", [[WEEK_MS, 50000.5], [1766404800000, 61358.53], [1766408400000, None]])
    sql = _discovery_rows(RELEASE, index)["load_hourly"].replace(f"{CHART_DATA}/410/DE/", f"{week.as_posix()}/")
    result = duckdb.connect().execute(sql)
    assert [column[0] for column in result.description] == list(_tables()["load_hourly"]["columns_hint"])
    assert result.fetchall() == [
        (datetime(2025, 12, 21, 23, 0), 50000.5),
        (datetime(2025, 12, 22, 12, 0), 61358.53),
        (datetime(2025, 12, 22, 13, 0), None),
    ]


def test_validations_pin_the_same_finished_week() -> None:
    for table in _source()["tables"]:
        (validation,) = table["validations"]
        assert validation["id"] == table["ref"]
        assert validation["source_release"] == RELEASE
        assert f"_DE_hour_{WEEK_MS}.json" in validation["direct_sql"]
        assert f"SET VARIABLE bnetza_smard_release = '{RELEASE}';" in validation["odd_sql"]
        assert f"FROM {table['ref']}\n" in validation["odd_sql"]
        assert "1766404800000" in validation["direct_sql"]
        assert "TIMESTAMP '2025-12-22 12:00:00'" in validation["odd_sql"]
