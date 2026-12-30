from __future__ import annotations

import re
from pathlib import Path

import duckdb

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "ucdp.nonstate-issues-support"
NAMESPACE = "odd.ucdp_nonstate_issues_support.x1_0"
BASE_URL = "https://ucdp.uu.se/downloads/nonstateconflict/"
ZIP_URL = f"{BASE_URL}UCDP_NS_IAD.csv.zip"
XLSX_URL = f"{BASE_URL}UCDP%20External%20Support%20in%20Non-state%20Conflict%20Dataset%20v.1.0.xlsx"
READERS = {
    "nonstate_issues": f"read_csv('zip://{ZIP_URL}/UCDP_NS_IAD.csv', header = true, all_varchar = true)",
    "nonstate_external_support": f"read_xlsx('{XLSX_URL}', all_varchar = true)",
}
TEXT_COLUMNS = {"side_a_name", "side_b_name", "side_a_components", "side_b_components", "location"}
BLOCKED_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
    "getvariable", "current_setting", "duckdb_settings", "duckdb_secrets",
}


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _tables() -> dict[str, dict]:
    return {table["id"]: table for table in _source()["tables"]}


def _paths() -> dict[str, str]:
    discover_sql = _source()["discovery"]["discover_sql"]
    rows = duckdb.connect().execute(discover_sql.rstrip().rstrip(";")).fetchall()
    assert {reader for _, reader, _ in rows} == {"sql"}
    return {name: path for name, _, path in rows}


def _facade_over(table_id: str, **values: str) -> duckdb.DuckDBPyRelation:
    """Run the facade SQL over one fixture row shaped like the all-VARCHAR file."""
    row = {
        column: ("" if column in TEXT_COLUMNS else "0") for column in _tables()[table_id]["columns_hint"]
    } | values
    cells = ", ".join(f"CAST('{value}' AS VARCHAR) AS \"{column}\"" for column, value in row.items())
    return duckdb.connect().sql(_paths()[table_id].replace(READERS[table_id], f"(SELECT {cells})"))


def _as_published(text: str) -> str:
    """Encode text the way the publisher's CSV does: three extra rounds of UTF-8 read as a single-byte charset."""

    def misread(raw: bytes) -> str:
        return "".join(chr(byte) for byte in raw)

    # Only the first round of the dash went through Windows-1252.
    text = text.encode("utf-8").decode("cp1252") if text == "–" else misread(text.encode("utf-8"))
    for _ in range(2):
        text = misread(text.encode("utf-8"))
    return text


def test_ucdp_nonstate_is_a_pinned_cc_by_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["license_url"] == "https://creativecommons.org/licenses/by/4.0/"
    for part in ("Issues and Actors Dataset version 1.0", "External Support", "von Uexkull", "Changes:"):
        assert part in source["attribution"]
    assert source["requirements"]["duckdb_extensions"] == [
        "httpfs", "excel", {"name": "zipfs", "repository": "community"}
    ]
    assert source["release"]["latest"]["url"] == ZIP_URL
    assert source["discovery"]["namespace"] == NAMESPACE
    assert source["discovery"]["force_download"] is True
    assert list(_tables()) == list(READERS)


def test_ucdp_nonstate_discovery_sql_is_safe_and_reads_one_file_per_table() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]
    assert discover_sql.count(";") == 1
    assert not set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower())) & BLOCKED_TOKENS

    paths = _paths()
    assert set(paths) == set(READERS)
    for table_id, path in paths.items():
        assert path.count(READERS[table_id]) == 1


def test_ucdp_nonstate_facade_types_match_the_column_hints() -> None:
    for table_id, table in _tables().items():
        relation = _facade_over(table_id)
        assert relation.columns == list(table["columns_hint"])
        for column, column_type in zip(relation.columns, relation.types):
            assert str(column_type) == ("VARCHAR" if column in TEXT_COLUMNS else "BIGINT"), column


def test_ucdp_nonstate_na_flags_become_null_not_zero() -> None:
    flags = ["issue_territory", "issue_authority", "issue_other", "subissue_livestock", "subissue_other"]
    missing = _facade_over("nonstate_issues", **{flag: "NA" for flag in flags})
    assert missing.project(", ".join(flags)).fetchall() == [(None,) * 5]


def test_ucdp_nonstate_facade_repairs_names_and_keeps_good_ones() -> None:
    guere = "Gu" + _as_published("é") + "r" + _as_published("é")
    assert guere != "Guéré"
    faction = "SLM/A " + _as_published("–") + " MM"
    repaired = _facade_over("nonstate_issues", side_a_name=guere, side_b_name=faction)
    assert repaired.project("side_a_name, side_b_name").fetchall() == [("Guéré", "SLM/A – MM")]

    for letter in "èêôç":
        fixed = _facade_over("nonstate_issues", side_a_name=_as_published(letter))
        assert fixed.project("side_a_name").fetchall() == [(letter,)]

    plain = _facade_over("nonstate_issues", side_a_name="Guéré", side_b_name="Abgal clan (Hawiye)")
    assert plain.project("side_a_name, side_b_name").fetchall() == [("Guéré", "Abgal clan (Hawiye)")]


def test_ucdp_nonstate_support_trims_text_and_turns_blanks_into_null() -> None:
    row = _facade_over("nonstate_external_support", location=" Kenya, Ethiopia ", side_a_components="")
    assert row.project("location, side_a_components").fetchall() == [("Kenya, Ethiopia", None)]


def test_ucdp_nonstate_validation_pairs_read_the_same_files_as_the_facade() -> None:
    def squash(sql: str) -> str:
        return " ".join(sql.split())

    paths = _paths()
    for table_id, table in _tables().items():
        [validation] = table["validations"]
        direct, odd = validation["direct_sql"], validation["odd_sql"]

        assert table["ref"] == validation["id"] == f"{NAMESPACE}.{table_id}"
        assert validation["compare"] == "exact"
        assert squash(paths[table_id]) in squash(direct)
        assert f"FROM {table['ref']}\n" in odd
        for sql in (direct, odd):
            assert f"ORDER BY {', '.join(validation['order_by'])}\nLIMIT {validation['limit']};" in sql


def test_ucdp_nonstate_warnings_cover_the_traps() -> None:
    shared = ("Africa only, 1989-2011", "at least 25 deaths", "Join on dyadid_new and year", "never join on them", "LEFT JOIN")
    traps = {
        "nonstate_issues": ("Issues overlap", "not 0", "gwno_location names one country", "do not join on names"),
        "nonstate_external_support": ("support_confirmed = 1", "who gave the support", "swapped ids"),
    }
    for table_id, table in _tables().items():
        warnings = "\n".join(table["warnings"])
        for trap in shared + traps[table_id]:
            assert trap in warnings
