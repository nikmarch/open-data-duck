from __future__ import annotations

import csv
import datetime
import re
from pathlib import Path

import duckdb
import pytest

from odd.registry import load_registry


SOURCE_ID = "un_peacekeeping.mission-resources"
NAMESPACE = "odd.un_peacekeeping.latest"
HDX = "https://data.humdata.org/dataset/"
APPROVED_URL = (
    HDX + "b63d765c-f0b9-47d6-911b-62c15a15d86c/resource/"
    "2607beba-bc20-43d0-9fb5-cf31dc448164/download/dpo-postsapproved.csv"
)
ACTUAL_URL = (
    HDX + "f6b91534-494c-45b1-97a4-cd01bafb4e72/resource/"
    "b1efbe57-2bbe-4f3b-9b05-6c2c2e891822/download/dpo-postsactual.csv"
)
AIRCRAFT_URL = (
    HDX + "63ddbde6-f38c-454e-beeb-73e05cc421d0/resource/"
    "06d8b502-f1b5-415a-b37d-029809f98059/download/dos-aircraftsbymission.csv"
)
# table id -> (HDX resource URLs in facade order, validation order_by, validation limit)
TABLES = {
    "mission_personnel": ([APPROVED_URL, ACTUAL_URL], ["approved"], 6),
    "mission_aircraft": ([AIRCRAFT_URL], ["mission_acronym"], 4),
}
BLOCKED_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
    "getvariable", "current_setting", "duckdb_settings", "duckdb_secrets",
}  # fmt: skip

PERSONNEL_HEADER = ["id", "mission_acronym", "document_symbol", "start_date", "end_date", "category", "subcategory"]
APPROVED_ROWS = [
    ["1", "MONUSCO", "A/80/624", "2024-07-01", "2025-06-30", "Military contingents", "", "11500", "2026-12-22"],
    ["2", "MINURSO", "A/78/583", "2022-07-01", "2023-06-30", "Government-provided personnel", "", "10", "2023-11-14"],
    ["3", "MINUSCA", "A/70/591", "2014-07-01", "2015-06-30", "Temporary positions", "National staff", "1", "2023-11-14"],
]
ACTUAL_ROWS = [
    ["1", "MONUSCO", "A/80/624", "2024-07-01", "2025-06-30", "Military contingents", "", "10128", "2026-12-22"],
    ["2", "MINURSO", "A/78/583", "2022-07-01", "2023-06-30", "Government-provided personnel", "", " -   ", "2023-11-14"],
    ["3", "MINUSCA", "A/70/591", "2014-07-01", "2015-06-30", "Temporary positions", "National staff", "", "2023-11-14"],
]
AIRCRAFT_HEADER = ["id", "mission_acronym", "fixed_wing", "rotary_wing", "uas_available", "last_update"]
AIRCRAFT_ROWS = [
    ["1", "UNMHA", "0", "1", "", "2019-08-31"],
    ["2", "MONUSCO", "7", "14", "Yes", "2026-11-30"],
    ["3", "MINUSMA", "6", "15", "yes", "2021-05-30"],
]


def _source() -> dict:
    registry = load_registry(Path("registry/sources.yml"))
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _tables() -> dict[str, dict]:
    return {table["id"]: table for table in _source()["tables"]}


def _facades() -> dict[str, str]:
    discover_sql = _source()["discovery"]["discover_sql"]
    rows = duckdb.connect().execute(discover_sql.rstrip().rstrip(";")).fetchall()
    assert [(name, reader) for name, reader, _ in rows] == [(name, "sql") for name in TABLES]
    return {name: sql for name, _, sql in rows}


def _tokens(sql: str) -> set[str]:
    return set(re.findall(r"[A-Za-z0-9_]+", sql.lower()))


def _write(path: Path, header: list[str], rows: list[list[str]]) -> Path:
    with path.open("w", newline="") as handle:
        writer = csv.writer(handle, lineterminator="\r\n")
        writer.writerows([header, *rows])
    return path


def _run_offline(tmp_path: Path, table_id: str, files: dict[str, Path]) -> list[tuple]:
    """Run the real facade SQL on local CSV files and check its columns against the hints."""
    sql = _facades()[table_id]
    for url, path in files.items():
        assert f"read_csv('{url}', header = true, all_varchar = true)" in sql
        sql = sql.replace(url, str(path))
    result = duckdb.connect().execute(f"SELECT * FROM ({sql}) ORDER BY id")
    columns = [column[0] for column in result.description]
    assert columns == list(_tables()[table_id]["columns_hint"])
    return result.fetchall()


def test_mission_resources_is_a_keyless_cc_by_igo_hdx_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "ckan"
    assert source["categories"] == ["conflict-humanitarian"]
    assert source["geography"] == [{"level": "global"}]
    assert source["authority"].startswith("United Nations Peace and Security Pillar (DPPA / DPO)")
    assert source["license_url"] == "https://creativecommons.org/licenses/by/3.0/igo/legalcode"
    assert "CC BY-IGO 3.0" in source["attribution"]
    assert "https://psdata.un.org" in source["attribution"]
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert "auth" not in source
    assert source["release"]["latest"]["url"] == APPROVED_URL
    assert source["discovery"]["namespace"] == NAMESPACE
    assert {name: table["ref"] for name, table in _tables().items()} == {name: f"{NAMESPACE}.{name}" for name in TABLES}


def test_mission_resources_refs_do_not_clash_with_other_un_peacekeeping_sources() -> None:
    refs = [
        table["ref"]
        for source in load_registry(Path("registry/sources.yml"))["sources"]
        if source.get("discovery", {}).get("namespace") == NAMESPACE
        for table in source["tables"]
    ]
    assert len(refs) == len(set(refs))


def test_mission_resources_discovery_is_safe_source_controlled_sql() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]
    assert not _tokens(discover_sql) & BLOCKED_TOKENS
    assert discover_sql.count(";") == 1

    for name, sql in _facades().items():
        urls, _, _ = TABLES[name]
        assert ";" not in sql
        assert not _tokens(sql) & BLOCKED_TOKENS
        # Stable HDX resource URLs only, never the short-lived signed S3 redirect target.
        assert re.findall(r"'(https://[^']+)'", sql) == urls
        assert "amazonaws" not in sql


def test_mission_personnel_facade_joins_the_files_and_reads_dashes_as_null(tmp_path: Path) -> None:
    approved = _write(tmp_path / "approved.csv", [*PERSONNEL_HEADER, "approved", "last_update"], APPROVED_ROWS)
    actual = _write(tmp_path / "actual.csv", [*PERSONNEL_HEADER, "actual_average", "last_update"], ACTUAL_ROWS)
    rows = _run_offline(tmp_path, "mission_personnel", {APPROVED_URL: approved, ACTUAL_URL: actual})
    july = lambda year: datetime.date(year, 7, 1)
    june = lambda year: datetime.date(year, 6, 30)
    assert rows == [
        (1, "MONUSCO", "A/80/624", july(2024), june(2025), "Military contingents", None, 11500, 10128, datetime.date(2026, 12, 22)),
        (2, "MINURSO", "A/78/583", july(2022), june(2023), "Government-provided personnel", None, 10, None, datetime.date(2023, 11, 14)),
        (3, "MINUSCA", "A/70/591", july(2014), june(2015), "Temporary positions", "National staff", 1, None, datetime.date(2023, 11, 14)),
    ]


def test_mission_personnel_facade_fails_on_a_non_numeric_actual_instead_of_hiding_it(tmp_path: Path) -> None:
    approved = _write(tmp_path / "approved.csv", [*PERSONNEL_HEADER, "approved", "last_update"], APPROVED_ROWS[:1])
    broken = [[*ACTUAL_ROWS[0][:7], "n/a", ACTUAL_ROWS[0][8]]]
    actual = _write(tmp_path / "actual.csv", [*PERSONNEL_HEADER, "actual_average", "last_update"], broken)
    with pytest.raises(duckdb.ConversionException):
        _run_offline(tmp_path, "mission_personnel", {APPROVED_URL: approved, ACTUAL_URL: actual})


def test_mission_aircraft_facade_pins_counts_and_reads_yes_as_true(tmp_path: Path) -> None:
    aircraft = _write(tmp_path / "aircraft.csv", AIRCRAFT_HEADER, AIRCRAFT_ROWS)
    rows = _run_offline(tmp_path, "mission_aircraft", {AIRCRAFT_URL: aircraft})
    assert rows == [
        (1, "UNMHA", 0, 1, None, datetime.date(2019, 8, 31)),
        (2, "MONUSCO", 7, 14, True, datetime.date(2026, 11, 30)),
        (3, "MINUSMA", 6, 15, True, datetime.date(2021, 5, 30)),
    ]


def test_mission_resources_facade_types_match_the_column_hints(tmp_path: Path) -> None:
    approved = _write(tmp_path / "approved.csv", [*PERSONNEL_HEADER, "approved", "last_update"], APPROVED_ROWS)
    actual = _write(tmp_path / "actual.csv", [*PERSONNEL_HEADER, "actual_average", "last_update"], ACTUAL_ROWS)
    aircraft = _write(tmp_path / "aircraft.csv", AIRCRAFT_HEADER, AIRCRAFT_ROWS)
    files = {APPROVED_URL: approved, ACTUAL_URL: actual, AIRCRAFT_URL: aircraft}
    expected = {
        "mission_personnel": {"id": "BIGINT", "start_date": "DATE", "end_date": "DATE", "approved": "INTEGER", "actual_average": "INTEGER", "last_update": "DATE"},
        "mission_aircraft": {"id": "BIGINT", "fixed_wing": "INTEGER", "rotary_wing": "INTEGER", "uas_available": "BOOLEAN", "last_update": "DATE"},
    }
    for table_id, sql in _facades().items():
        for url, path in files.items():
            sql = sql.replace(url, str(path))
        types = {row[0]: row[1] for row in duckdb.connect().execute(f"DESCRIBE {sql}").fetchall()}
        hints = _tables()[table_id]["columns_hint"]
        assert {name: types[name] for name in expected[table_id]} == expected[table_id]
        for name, column_type in expected[table_id].items():
            assert f"({column_type}" in hints[name]
        for name in set(types) - set(expected[table_id]):
            assert types[name] == "VARCHAR"


@pytest.mark.parametrize("table_id", sorted(TABLES))
def test_mission_resources_tables_have_matching_validation_pairs(table_id: str) -> None:
    urls, order_by, limit = TABLES[table_id]
    table = _tables()[table_id]
    ref = f"{NAMESPACE}.{table_id}"
    assert table["ref"] == ref
    assert table["rows_basis"] == "full"

    (validation,) = table["validations"]
    assert validation["id"] == ref
    assert validation["release"] == "latest"
    assert validation["source_release_floats"] is True
    assert validation["compare"] == "exact"
    assert validation["order_by"] == order_by
    assert validation["limit"] == limit

    direct_sql = validation["direct_sql"]
    odd_sql = validation["odd_sql"]
    for url in urls:
        assert f"read_csv('{url}', header = true)" in direct_sql
    assert f"FROM {ref}\n" in odd_sql
    assert "read_csv" not in odd_sql
    # Same filter, same order, same limit on both sides; only the direct side carries table aliases.
    tail = lambda sql: re.sub(r"\b[ab]\.", "", sql[sql.index("WHERE") :])
    assert tail(direct_sql) == tail(odd_sql)


def test_mission_resources_warnings_cover_data_quality_quirks() -> None:
    personnel = "\n".join(_tables()["mission_personnel"]["warnings"])
    assert "Only 11 missions" in personnel
    assert "average over the budget year" in personnel
    assert "not unique" in personnel
    assert "document_symbol" in personnel
    assert "un_peacekeeping.uniformed_personnel" in personnel

    aircraft = "\n".join(_tables()["mission_aircraft"]["warnings"])
    assert "Always filter one last_update" in aircraft
    assert "NULL means not reported" in aircraft
    assert "special political missions" in aircraft
    assert "2021-05-30" in aircraft
