from __future__ import annotations

import csv
import io
import re
from pathlib import Path

import duckdb
import pytest

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "ucdp.actor"
NAMESPACE = "odd.ucdp_actor.x26_1"
BASE_URL = "https://ucdp.uu.se/downloads/actor"
PATHS = {
    "actors": f"zip://{BASE_URL}/ucdp-actor-261-csv.zip/Actor_v26_1.csv",
    "conflict_id_map": f"{BASE_URL}/translate_conf.csv",
    "dyad_id_map": f"{BASE_URL}/translate_dyad.csv",
    "actor_id_map": f"{BASE_URL}/translate_actor.csv",
}


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _tables() -> dict[str, dict]:
    return {table["id"]: table for table in _source()["tables"]}


def _discovery_rows() -> dict[str, tuple]:
    discover_sql = _source()["discovery"]["discover_sql"]
    rows = duckdb.connect().execute(discover_sql.rstrip().rstrip(";")).fetchall()
    return {row[0]: row for row in rows}


def _read_local(table_id: str, path: Path, rows: list[dict[str, str]]) -> list[dict]:
    """Run the facade SQL on a small file written the way UCDP writes it."""
    sql = _discovery_rows()[table_id][2]
    header = re.findall(r"'(\w+)': '(?:BIGINT|VARCHAR)'", sql)
    buffer = io.StringIO()
    writer = csv.DictWriter(buffer, header, restval="", lineterminator="\r\n")
    writer.writeheader()
    writer.writerows(rows)
    path.write_bytes(buffer.getvalue().encode("windows-1252"))

    con = duckdb.connect()
    try:
        con.execute("INSTALL encodings")
        con.execute("LOAD encodings")
    except duckdb.Error as error:
        pytest.skip(f"encodings extension unavailable: {error}")
    result = con.execute(sql.replace(PATHS[table_id], str(path)))
    names = [column[0] for column in result.description]
    return [dict(zip(names, row)) for row in result.fetchall()]


def test_ucdp_actor_is_a_pinned_cc_by_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["license_url"] == "https://creativecommons.org/licenses/by/4.0/"
    assert "version 26.1" in source["attribution"]
    assert "10.1093/jopres/xjag046" in source["attribution"]
    assert "Changes:" in source["attribution"]
    assert source["requirements"]["duckdb_extensions"] == [
        "httpfs",
        "encodings",
        {"name": "zipfs", "repository": "community"},
    ]
    assert source["discovery"]["namespace"] == NAMESPACE
    assert list(_tables()) == list(PATHS)


def test_ucdp_actor_validation_pairs_read_the_same_files_as_the_facade() -> None:
    rows = _discovery_rows()
    assert set(rows) == set(PATHS)
    for table_id, table in _tables().items():
        [validation] = table["validations"]
        _, reader, sql = rows[table_id]

        assert table["ref"] == f"{NAMESPACE}.{table_id}"
        assert validation["id"] == table["ref"]
        assert validation["compare"] == "exact"
        assert reader == "sql"
        assert f"'{PATHS[table_id]}'" in sql
        assert f"'{PATHS[table_id]}'" in validation["direct_sql"]
        assert f"FROM {table['ref']}" in validation["odd_sql"]


def test_ucdp_actor_facade_cleans_names_and_drops_empty_rows(tmp_path: Path) -> None:
    rows = _read_local(
        "actors",
        tmp_path / "actors.csv",
        [
            {
                "ActorId": "422",
                "NameData": "AFDL ",
                "NameOrigFull": "n/a",
                "NameOrigFullEng": "Alliance of Democratic Forces for the Liberation of Congo-\nKinshasa",
                "NewNameFullMotherTongue": "Résistance – ’Iraq",
                "Org": "1",
                "ConflictId": "283, 408",
                "ActorIdPrev": "204, 1067",
                "Version": "26.1",
            },
            {},
            {},
        ],
    )

    [row] = rows
    assert list(row) == list(_tables()["actors"]["columns_hint"])
    assert (row["ActorId"], row["Org"], row["Version"]) == (422, 1, "26.1")
    assert row["NameData"] == "AFDL"
    assert row["NameOrigFull"] is None
    assert row["NameOrigFullEng"].endswith("Liberation of Congo-Kinshasa")
    assert row["NewNameFullMotherTongue"] == "Résistance – ’Iraq"
    assert (row["ConflictId"], row["ActorIdPrev"], row["OSID"]) == ("283, 408", "204, 1067", None)


def test_ucdp_id_maps_keep_text_codes_and_types(tmp_path: Path) -> None:
    conflicts = _read_local(
        "conflict_id_map",
        tmp_path / "conf.csv",
        [{"new_id": "333", "old_id": "137"}, {"new_id": "1", "old_id": "XXX700"}],
    )
    assert conflicts == [{"new_id": 333, "old_id": "137"}, {"new_id": 1, "old_id": "XXX700"}]

    [dyad] = _read_local(
        "dyad_id_map",
        tmp_path / "dyad.csv",
        [{"new_id": "1164", "old_id": "481", "name": "Government of Gabon - Civilians", "type_of_violence": "3"}],
    )
    assert list(dyad) == list(_tables()["dyad_id_map"]["columns_hint"])
    assert (dyad["old_id"], dyad["type_of_violence"]) == (481, 3)


def test_ucdp_actor_warns_about_traps() -> None:
    warnings = {name: "\n".join(table["warnings"]) for name, table in _tables().items()}

    for trap in ("string_split", "OSID <> ActorId", "not unique", "question marks", "no dates", "LEFT JOIN"):
        assert trap in warnings["actors"]
    assert "together with type_of_violence" in warnings["dyad_id_map"]
    assert "regexp_full_match" in warnings["conflict_id_map"]
    for name in ("conflict_id_map", "dyad_id_map", "actor_id_map"):
        assert "Old and new ids overlap" in warnings[name]
