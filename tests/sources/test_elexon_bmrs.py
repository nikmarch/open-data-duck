from __future__ import annotations

import json
import re
from datetime import date, datetime
from pathlib import Path

import duckdb

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
API = "https://data.elexon.co.uk/bmrs/api/v1/"
ENDPOINTS = {
    "generation_by_fuel": "datasets/FUELHH",
    "interconnector_flows": "generation/outturn/interconnectors",
}
# Native ValidateSourceControlledSql tokenizes on non-alphanumerics and rejects these.
BLOCKED_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
    "getvariable", "current_setting", "duckdb_settings", "duckdb_secrets",
}


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == "elexon.bmrs")


def _paths(release: str) -> dict[str, str]:
    sql = _source()["discovery"]["discover_sql"].replace("{release}", release)
    rows = duckdb.connect().execute(sql).fetchall()
    assert {reader for _, reader, _ in rows} == {"sql"}
    return {name: path for name, _, path in rows}


def _write_json(path: Path, rows: list[dict]) -> str:
    path.write_text(json.dumps({"metadata": {"datasets": []}, "data": rows}), encoding="utf-8")
    return path.as_posix()


def test_licence_and_tables() -> None:
    source = _source()
    assert source["status"] == "candidate"
    assert source["attribution"].startswith("Contains BMRS data © Elexon Limited copyright and database right [year].")
    assert {table["id"]: table["ref"] for table in source["tables"]} == {
        name: f"odd.elexon.latest.{name}" for name in ENDPOINTS
    }


def test_source_controlled_sql_passes_the_native_rules() -> None:
    source = _source()
    # The API answers HEAD with 404.
    assert source["discovery"]["force_download"] is True
    for sql in (source["discovery"]["discover_sql"], source["release"]["latest"]["resolve_sql"]):
        assert sql.count(";") == 1
        assert not set(re.findall(r"[A-Za-z0-9_]+", sql.lower())) & BLOCKED_TOKENS


def test_release_is_the_last_day_of_a_seven_day_window() -> None:
    for release, first_day in (("2026-12-01", "2026-11-25"), ("2026-03-02", "2026-02-24")):
        paths = _paths(release)
        assert set(paths) == set(ENDPOINTS)
        for name, endpoint in ENDPOINTS.items():
            url = f"{API}{endpoint}?format=json&settlementDateFrom={first_day}&settlementDateTo={release}"
            assert f"read_json('{url}'" in paths[name]
            assert ";" not in paths[name]


def test_facade_sql_flattens_and_types_the_rows(tmp_path: Path) -> None:
    common = {
        "publishTime": "2026-12-02T00:00:00Z",
        "startTime": "2026-12-01T23:30:00Z",
        "settlementDate": "2026-12-01",
        "settlementPeriod": 48,
        "generation": -256,
    }
    extra = {
        "generation_by_fuel": {"dataset": "FUELHH", "fuelType": "INTELEC"},
        "interconnector_flows": {
            "dataset": "INTOUTHH",
            "settlementDateTimezone": "Europe/London",
            "interconnectorName": "Eleclink (INTELEC)",
        },
    }
    tables = {table["id"]: table for table in _source()["tables"]}
    for name, path in _paths("2026-12-01").items():
        fixture = _write_json(tmp_path / f"{name}.json", [common | extra[name]])
        result = duckdb.connect().execute(re.sub(r"https://[^']+", fixture, path))
        columns = [column[0] for column in result.description]
        assert columns == list(tables[name]["columns_hint"])
        assert dict(zip(columns, result.fetchone())) == common | extra[name] | {
            "publishTime": datetime(2026, 12, 2),
            "startTime": datetime(2026, 12, 1, 23, 30),
            "settlementDate": date(2026, 12, 1),
        }


def test_latest_is_the_day_before_the_newest_settlement_day(tmp_path: Path) -> None:
    fixture = _write_json(
        tmp_path / "latest.json",
        [{"settlementDate": day, "generation": 1} for day in ("2027-01-01", "2026-12-31", "2026-12-30")],
    )
    sql = re.sub(r"https://[^']+", fixture, _source()["release"]["latest"]["resolve_sql"])
    assert duckdb.connect().execute(sql).fetchall() == [("2026-12-31",)]


def test_validation_pairs_run_the_same_query_on_both_sides() -> None:
    for table in _source()["tables"]:
        (validation,) = table["validations"]
        direct_sql, odd_sql = validation["direct_sql"], validation["odd_sql"]
        assert validation["source_release"] == "2026-12-01"
        assert "SET VARIABLE elexon_release = '2026-12-01';" in odd_sql
        assert f"FROM {table['ref']}\n" in odd_sql
        assert "SET force_download = true;" in direct_sql
        assert "SET force_download = true;" in odd_sql
        assert direct_sql[direct_sql.rindex("WHERE ") :] == odd_sql[odd_sql.rindex("WHERE ") :]
