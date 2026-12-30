from __future__ import annotations

import re
from pathlib import Path

import duckdb

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "ucdp.cace"
NAMESPACE = "odd.ucdp_cace.x18_1"
CSV_URL = "https://ucdp.uu.se/downloads/cace/CACE_1989-2017.csv"
BLOCKED_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
    "getvariable", "current_setting", "duckdb_settings", "duckdb_secrets",
}
CITY_FLAGS = ("City", "Capital", "Majorcity", "Top3cities")


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _facade_sql() -> str:
    discover_sql = _source()["discovery"]["discover_sql"]
    [(name, reader, path)] = duckdb.connect().execute(discover_sql.rstrip().rstrip(";")).fetchall()
    assert (name, reader) == ("events", "sql")
    return path


def _write_fixture(path: Path, columns: list[str], events: list[dict[str, str]]) -> None:
    # Like the published file: CRLF rows, a header with a space in one name, and two empty fields at the end.
    header = ";".join("CACE cityname" if column == "city_name" else column for column in columns)
    rows = [";".join(event.get(column, "") for column in columns) for event in events]
    path.write_bytes("".join(f"{line};;\r\n" for line in [header, *rows]).encode())


def test_ucdp_cace_is_a_pinned_cc_by_httpfs_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["categories"] == ["conflict-humanitarian"]
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["license_url"] == "https://creativecommons.org/licenses/by/4.0/"
    assert "CC BY 4.0" in source["attribution"]
    assert "GED version 18.1" in source["attribution"]
    assert "Elfversson" in source["attribution"]
    assert source["release"]["latest"]["url"] == CSV_URL
    assert source["discovery"]["namespace"] == NAMESPACE


def test_ucdp_cace_discovery_sql_is_safe() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]

    assert not set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower())) & BLOCKED_TOKENS
    # The file is semicolon-delimited; the native validator allows only the final semicolon.
    assert discover_sql.count(";") == 1


def test_ucdp_cace_validation_pair_reads_the_same_file_with_the_same_options() -> None:
    [table] = _source()["tables"]
    [validation] = table["validations"]

    assert table["ref"] == validation["id"] == f"{NAMESPACE}.events"
    assert f"FROM {table['ref']}" in validation["odd_sql"]
    assert "read_csv" not in validation["odd_sql"]

    def reader_call(sql: str) -> str:
        return " ".join(re.search(r"read_csv\(.*?\}\)", sql, re.DOTALL).group().split())

    assert CSV_URL in reader_call(validation["direct_sql"])
    assert reader_call(validation["direct_sql"]) == reader_call(_facade_sql())


def test_ucdp_cace_facade_parses_the_quirks_of_the_file(tmp_path: Path) -> None:
    [table] = _source()["tables"]
    columns = list(table["columns_hint"])
    fixture = tmp_path / "cace.csv"
    in_city = dict.fromkeys(CITY_FLAGS, "1")
    not_coded = dict.fromkeys(CITY_FLAGS, ".")
    _write_fixture(
        fixture,
        columns,
        [
            {"id": "1", "city_name": "‘Adan ", "gwnob": "NA", "date_start": "9/25/2010", "best": "2", **in_city},
            {"id": "2", "gwnoa": "900, 200, 2", "gwnob": "645", "date_start": "12/3/2003", "best": "0", "City": "0"},
            {"id": "3", "date_start": "4/7/1994", "best": "300559", **not_coded},
        ],
    )
    connection = duckdb.connect()
    connection.execute(f"CREATE TABLE events AS {_facade_sql().replace(CSV_URL, str(fixture))}")

    schema = {name: column_type for name, column_type, *_ in connection.execute("DESCRIBE events").fetchall()}
    assert list(schema) == columns
    assert {schema[flag] for flag in CITY_FLAGS} == {"BIGINT"}
    assert (schema["date_start"], schema["best"], schema["latitude"]) == ("DATE", "BIGINT", "DOUBLE")
    assert connection.execute(
        "SELECT City, Top3cities, city_name, gwnoa, gwnob, date_start::VARCHAR, best FROM events ORDER BY id"
    ).fetchall() == [
        (1, 1, "‘Adan", None, None, "2010-09-25", 2),
        (0, None, None, "900, 200, 2", 645, "2003-12-03", 0),
        (None, None, None, None, None, "1994-04-07", 300559),
    ]


def test_ucdp_cace_warns_about_uncoded_events_and_ged_overlap() -> None:
    [table] = _source()["tables"]
    warnings = "\n".join(table["warnings"])

    for text in ("Rwanda 1994", "does not mean rural", "Airport", "ucdp.ged", "2017"):
        assert text in warnings
