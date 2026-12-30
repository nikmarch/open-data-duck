from __future__ import annotations

import re
from pathlib import Path

import duckdb

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "ucdp.deco"
NAMESPACE = "odd.ucdp_deco.x1_0"
CSV_URL = "https://ucdp.uu.se/downloads/deco/DECO_v.1.0.csv"
BLOCKED_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
    "getvariable", "current_setting", "duckdb_settings", "duckdb_secrets",
}


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _facade_sql() -> str:
    discover_sql = _source()["discovery"]["discover_sql"]
    [(name, reader, path)] = duckdb.connect().execute(discover_sql.rstrip().rstrip(";")).fetchall()
    assert (name, reader) == ("events", "sql")
    return path


def _write_fixture(path: Path, columns: list[str], events: list[dict[str, str]]) -> None:
    # Like the published file: a CRLF header, LF rows and newlines inside quoted text.
    header = ",".join(f'"{column}"' for column in columns)
    rows = [",".join(event.get(column, "NA") for column in columns) for event in events]
    path.write_bytes((header + "\r\n" + "\n".join(rows) + "\n").encode())


def test_ucdp_deco_is_a_pinned_cc_by_httpfs_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["categories"] == ["conflict-humanitarian", "elections"]
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["license_url"] == "https://creativecommons.org/licenses/by/4.0/"
    assert "CC BY 4.0" in source["attribution"]
    assert "10.1177/00220027211021620" in source["attribution"]
    assert source["release"]["latest"]["url"] == CSV_URL
    assert source["discovery"]["namespace"] == NAMESPACE


def test_ucdp_deco_discovery_sql_is_safe() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]

    assert not set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower())) & BLOCKED_TOKENS
    assert discover_sql.count(";") == 1


def test_ucdp_deco_validation_pair_reads_the_same_file_with_the_same_options() -> None:
    [table] = _source()["tables"]
    [validation] = table["validations"]

    assert table["ref"] == validation["id"] == f"{NAMESPACE}.events"
    assert f"FROM {table['ref']}" in validation["odd_sql"]
    assert "read_csv" not in validation["odd_sql"]

    def reader_call(sql: str) -> str:
        return " ".join(re.search(r"read_csv\(.*?\}\)", sql, re.DOTALL).group().split())

    assert CSV_URL in reader_call(validation["direct_sql"])
    assert reader_call(validation["direct_sql"]) == reader_call(_facade_sql())


def test_ucdp_deco_facade_parses_the_quirks_of_the_file(tmp_path: Path) -> None:
    [table] = _source()["tables"]
    columns = list(table["columns_hint"])
    fixture = tmp_path / "deco.csv"
    _write_fixture(
        fixture,
        columns,
        [
            {
                "id": "1", "date_start": "2/21/2012", "latitude": '"12.16667"', "longitude": '"123.58333Masbate"',
                "source_article": '"Reuters, ""Four killed""\nAFP, 2012"', "electoral_type": '"1;2,3"', "electoral_side_a_2": "",
            },
            {"id": "2", "date_start": "12/3/1993", "longitude": '".015864"', "electoral_type": '"1"'},
            {"id": "3", "date_start": "1/1/1989", "longitude": '"-.842693"', "electoral_type": '"2"'},
            {"id": "4", "date_start": "1/1/1989", "longitude": '"37"', "electoral_type": '"2"'},
            {"id": "5", "date_start": "1/1/1989", "longitude": '"NA"', "electoral_type": '"5"'},
        ],
    )
    connection = duckdb.connect()
    connection.execute(f"CREATE TABLE events AS {_facade_sql().replace(CSV_URL, str(fixture))}")

    schema = {name: column_type for name, column_type, *_ in connection.execute("DESCRIBE events").fetchall()}
    assert list(schema) == columns
    assert (schema["longitude"], schema["latitude"], schema["best"]) == ("DOUBLE", "DOUBLE", "BIGINT")
    assert {schema[name] for name in ("electoral_type", "electoral_timing", "electoral_targets")} == {"VARCHAR"}
    assert connection.execute("SELECT longitude FROM events ORDER BY id").fetchall() == [
        (123.58333,), (0.015864,), (-0.842693,), (37.0,), (None,),
    ]
    assert connection.execute(
        "SELECT date_start::VARCHAR, electoral_type, electoral_side_a_2, source_article FROM events WHERE id = 1"
    ).fetchall() == [("2012-02-21", "1;2,3", None, 'Reuters, "Four killed"\nAFP, 2012')]


def test_ucdp_deco_warns_about_scope_and_multi_code_columns() -> None:
    [table] = _source()["tables"]
    warnings = "\n".join(table["warnings"])

    for text in ("electoral_vio_uncertainty = 2", "regexp_split_to_array", "ucdp.ged", "2017"):
        assert text in warnings
