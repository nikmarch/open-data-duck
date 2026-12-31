from __future__ import annotations

import re
from pathlib import Path

import duckdb

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "un_peacekeeping.mandates"
REF = "odd.un_peacekeeping.latest.mandate_provisions"
CSV_URL = (
    "https://data.humdata.org/dataset/1383fd15-5522-48db-bebd-1e19203c9cf2/resource/"
    "8bd26eb2-ae9f-4ee0-bcc1-701d2003f449/download/dppa-fieldmissions.csv"
)
BLOCKED_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
    "getvariable", "current_setting", "duckdb_settings", "duckdb_secrets",
}
COLUMNS = [
    "id", "para_number", "para_type", "mission", "component", "resolution_number", "section_text",
    "date_of_adoption", "last_update",
]


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _discovery_row() -> tuple:
    discover_sql = _source()["discovery"]["discover_sql"]
    (row,) = duckdb.connect().execute(discover_sql.rstrip().rstrip(";")).fetchall()
    return row


def _tokens(sql: str) -> set[str]:
    return set(re.findall(r"[A-Za-z0-9_]+", sql.lower()))


def test_un_mandates_is_a_keyless_cc_by_igo_hdx_source() -> None:
    source = _source()
    assert source["status"] == "candidate"
    assert source["source_type"] == "ckan"
    assert source["license_url"] == "https://creativecommons.org/licenses/by/3.0/igo/legalcode"
    assert "CC BY-IGO 3.0" in source["attribution"]
    assert "Changes: ODD" in source["attribution"]
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert "auth" not in source
    assert source["release"]["latest"]["url"] == CSV_URL
    assert source["discovery"]["namespace"] == "odd.un_peacekeeping.latest"

    (table,) = source["tables"]
    assert table["ref"] == REF
    assert list(table["columns_hint"]) == COLUMNS


def test_un_mandates_discovery_is_safe_source_controlled_sql() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]
    assert not _tokens(discover_sql) & BLOCKED_TOKENS
    assert discover_sql.count(";") == 1

    name, reader, path = _discovery_row()
    assert (name, reader) == ("mandate_provisions", "sql")
    assert ";" not in path
    assert not _tokens(path) & BLOCKED_TOKENS
    # Stable HDX resource URL only, never the short-lived signed S3 redirect target.
    assert path.endswith(f"FROM read_csv('{CSV_URL}', header = true, all_varchar = true)")


def test_un_mandates_facade_cleans_the_published_quirks() -> None:
    con = duckdb.connect()
    con.execute(f"CREATE TABLE raw ({', '.join(column + ' VARCHAR' for column in COLUMNS)})")
    movement = "Protection of humanitarian/UN personnel and facilities/{}ree movement of personnel and equipment"
    con.executemany(
        f"INSERT INTO raw VALUES ({', '.join('?' * len(COLUMNS))})",
        [
            ["1", "7(a)(iii)", "OP ", "BINUH ", movement.format("f"), "S/RES/2489(2019)", " One\\r\\nTwo ", "2019-09-17", "2026-12-30"],
            ["2", "  ", "Letter", "UNSCOL", movement.format("F"), "S/2007/86", "\\r\\n One\r\nTwo", "2007-02-13", "2026-12-30"],
            ["3", None, "PRST", "UNOCA", "Political process", "S/RES/2149 (2014) ", "One", "2014-04-10", "2026-12-30"],
        ],
    )
    path = _discovery_row()[2]
    local_sql = path[: path.index("FROM read_csv(")] + "FROM raw"

    types = {row[0]: row[1] for row in con.execute(f"DESCRIBE {local_sql}").fetchall()}
    assert list(types) == COLUMNS
    assert (types["id"], types["date_of_adoption"], types["last_update"]) == ("BIGINT", "DATE", "DATE")

    rows = con.execute(
        "SELECT para_number, para_type, mission, component, resolution_number, section_text"
        f" FROM ({local_sql}) ORDER BY id"
    ).fetchall()
    assert rows == [
        ("7(a)(iii)", "OP", "BINUH", movement.format("F"), "S/RES/2489 (2019)", "One\nTwo"),
        (None, "Letter", "UNSCOL", movement.format("F"), "S/2007/86", "One\nTwo"),
        (None, "PRST", "UNOCA", "Political process", "S/RES/2149 (2014)", "One"),
    ]


def test_un_mandates_table_has_matching_validation_pair() -> None:
    (validation,) = _source()["tables"][0]["validations"]
    assert validation["id"] == REF
    assert validation["release"] == "latest"
    assert validation["source_release_floats"] is True
    assert validation["compare"] == "exact"
    assert validation["limit"] == 5

    direct_sql = validation["direct_sql"]
    odd_sql = validation["odd_sql"]
    assert CSV_URL in direct_sql
    # The control has to merge the two spellings itself, or the pair cannot match.
    assert "replace(component, '/free movement', '/Free movement')" in direct_sql
    assert f"FROM {REF}\n" in odd_sql
    assert "read_csv" not in odd_sql
    assert direct_sql[direct_sql.index("GROUP BY") :] == odd_sql[odd_sql.index("GROUP BY") :]


def test_un_mandates_warnings_cover_the_counting_traps() -> None:
    warnings = "\n".join(_source()["tables"][0]["warnings"])
    assert "count(DISTINCT resolution_number)" in warnings
    assert "exact repeats" in warnings
    assert "not a history of all UN missions" in warnings
    assert "MINURSO" in warnings
    assert "odd.un_peacesecurity.latest.votes" in warnings
