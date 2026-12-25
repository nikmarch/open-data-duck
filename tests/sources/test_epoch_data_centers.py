from __future__ import annotations

import re
from datetime import date
from pathlib import Path

import duckdb
import pytest

from odd.registry import load_registry


SOURCE_ID = "epoch.data-centers"
NAMESPACE = "odd.epoch.latest"
BASE_URL = "https://epoch.ai/data/data_centers"
TABLE_IDS = ["data_centers", "data_center_timelines"]
# Published layout: names with spaces and units, quoted text with line breaks.
# Every number here is whole, so type detection alone would give BIGINT.
SAMPLES = {
    "data_centers": (
        "Name,Current H100 equivalents,Current power (MW),Current total capital cost (2025 USD billions),Owner,Users,"
        "Selected Sources,Calculations sheet,Project,Current chip types,All chip types,Investors,Construction companies,"
        "Energy companies,Country,Address\n"
        'Site A,10,1246,47,Meta #confident,"OpenAI #likely, Microsoft #likely","- [One](https://a.example) \n'
        '- [Two](https://b.example)",https://sheet.example,,"B200,B300","B200,B300",,,,United States,"1 Road, Town"\n'
    ),
    "data_center_timelines": (
        "Data center,Date,Construction status,Buildings operational,IT power (MW),Power (MW),H100 equivalents,"
        "Performance (8-bit OP/s),Total capital cost (2025 USD billions),Compute cost (2025 USD billions),"
        "Construction cost (2025 USD billions),Annual operating cost (2025 USD billions),Water use (MGD),"
        "Current H100 equivalents (from Data center)\n"
        'Site A,2025-10-19,"Looks ""complete"", mostly.",1,239,323,277918,5.5e+20,9,6,3,1,,10\n'
    ),
}
EXPECTED = {
    "data_centers": (
        "Site A", 10.0, 1246.0, 47.0, "Meta #confident", "OpenAI #likely, Microsoft #likely",
        "- [One](https://a.example) \n- [Two](https://b.example)", "https://sheet.example", None, "B200,B300", "B200,B300",
        None, None, None, "United States", "1 Road, Town",
    ),
    "data_center_timelines": (
        "Site A", date(2025, 10, 19), 'Looks "complete", mostly.', 1.0, 239.0, 323.0, 277918.0, 5.5e20, 9.0, 6.0, 3.0, 1.0,
        None, 10.0,
    ),
}
# Same list as ValidateSourceControlledSql in src/open_data_duck_extension.cpp.
BLOCKED_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
    "getvariable", "current_setting", "duckdb_settings", "duckdb_secrets",
}


def _source() -> dict:
    registry = load_registry(Path("registry/sources.yml"))
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _tables() -> dict[str, dict]:
    return {table["id"]: table for table in _source()["tables"]}


def _paths() -> dict[str, str]:
    rows = duckdb.connect().execute(_source()["discovery"]["discover_sql"]).fetchall()
    assert {row[1] for row in rows} == {"sql"}
    return {row[0]: row[2] for row in rows}


def test_epoch_declares_two_tables() -> None:
    assert _source()["discovery"]["namespace"] == NAMESPACE
    assert {name: table["ref"] for name, table in _tables().items()} == {name: f"{NAMESPACE}.{name}" for name in TABLE_IDS}
    assert set(_paths()) == set(TABLE_IDS)


def test_epoch_discovery_sql_passes_the_native_sandbox() -> None:
    discover_sql = _source()["discovery"]["discover_sql"].strip().removesuffix(";")
    for sql in (discover_sql, *_paths().values()):
        assert ";" not in sql
        assert not set(re.findall(r"[a-z0-9_]+", sql.lower())) & BLOCKED_TOKENS


@pytest.mark.parametrize("table_id", TABLE_IDS)
def test_epoch_facade_reads_the_published_layout(tmp_path: Path, table_id: str) -> None:
    sample = tmp_path / f"{table_id}.csv"
    sample.write_text(SAMPLES[table_id], encoding="utf-8", newline="")
    url = f"{BASE_URL}/{table_id}.csv"
    sql = _paths()[table_id]
    assert sql.count(url) == 1
    cursor = duckdb.connect().execute(sql.replace(url, str(sample)))
    hints = _tables()[table_id]["columns_hint"]
    assert [column[0] for column in cursor.description] == list(hints)
    # Each hint starts with the column's real type.
    assert [str(column[1]) for column in cursor.description] == [hint.split()[0] for hint in hints.values()]
    assert cursor.fetchall() == [EXPECTED[table_id]]


@pytest.mark.parametrize("table_id", TABLE_IDS)
def test_epoch_validation_pairs_compare_the_same_rows(table_id: str) -> None:
    table = _tables()[table_id]
    (validation,) = table["validations"]
    direct_from = f"FROM read_csv('{BASE_URL}/{table_id}.csv')\n"
    odd_from = f"FROM {table['ref']}\n"
    assert validation["id"] == table["ref"]
    direct_select = validation["direct_sql"].split("LOAD httpfs;\n")[1]
    odd_select = validation["odd_sql"].split("(TYPE open_data_duck);\n")[1]
    assert direct_select.replace(direct_from, odd_from) == odd_select


def test_epoch_warns_about_misleading_reads() -> None:
    warnings = {name: "\n".join(table["warnings"]) for name, table in _tables().items()}
    for text in warnings.values():
        assert "within a factor of 1.4" in text
        assert "Not a full list" in text
    assert "is IT power only" in warnings["data_centers"]
    assert "split_part(Owner, ' #', 1)" in warnings["data_centers"]
    assert "Do not sum rows over dates" in warnings["data_center_timelines"]
    assert "Date <= current_date" in warnings["data_center_timelines"]
