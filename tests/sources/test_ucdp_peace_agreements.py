from __future__ import annotations

import re
from pathlib import Path

import duckdb

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "ucdp.peace-agreements"
NAMESPACE = "odd.ucdp_peace_agreements.x22_2"
REF = f"{NAMESPACE}.agreements"
URL = "https://ucdp.uu.se/downloads/peace/ucdp-peace-agreements-222.xlsx"
READ_XLSX = f"read_xlsx('{URL}', all_varchar = true)"
DATE_COLUMNS = {"pa_date", "duration"}
TEXT_COLUMNS = {
    "gwno", "conflict_id", "conflict_name", "dyad_id", "dyad_name", "actor_id", "actor_name", "incompatibility",
    "pa_name", "pa_comment", "pa_sign", "c_sign", "pa_3rd", "c_3rd", "c_duration", "linktofulltextagreement", "version",
}
PROVISION_GROUPS = {
    "mil_prov": ("cease", "intarmy", "ddr", "withd"),
    "pol_prov": ("pp", "intgov", "intciv", "elections", "interim", "natalks", "shagov"),
    "terr_prov": ("aut", "fed", "ind", "ref", "shaloc", "regdev", "cul", "demarcation", "locgov"),
    "justice_prov": ("amn", "pris", "recon", "return"),
}
BLOCKED_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
    "getvariable", "current_setting", "duckdb_settings", "duckdb_secrets",
}


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _table() -> dict:
    [table] = _source()["tables"]
    return table


def _path() -> str:
    discover_sql = _source()["discovery"]["discover_sql"]
    [(name, reader, path)] = duckdb.connect().execute(discover_sql.rstrip().rstrip(";")).fetchall()
    assert (name, reader) == ("agreements", "sql")
    return path


def _facade_over(**values: str) -> duckdb.DuckDBPyRelation:
    """Run the facade SQL over one fixture row shaped like the all-VARCHAR workbook."""
    row = {column: "0" for column in _table()["columns_hint"]}
    row |= {column: "" for column in TEXT_COLUMNS | DATE_COLUMNS | {"ended"}}
    row |= {"pa_date": "2020-10-03"} | values
    cells = ", ".join(f"CAST('{value}' AS VARCHAR) AS \"{column}\"" for column, value in row.items())
    return duckdb.connect().sql(_path().replace(READ_XLSX, f"(SELECT {cells})"))


def test_ucdp_peace_agreements_is_a_pinned_cc_by_xlsx_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["license_url"] == "https://creativecommons.org/licenses/by/4.0/"
    for part in ("version 22.2", "Pettersson", "Högbladh", "Changes:"):
        assert part in source["attribution"]
    assert source["requirements"] == {"duckdb_extensions": ["httpfs", "excel"]}
    assert source["release"]["latest"]["url"] == URL
    assert source["discovery"]["namespace"] == NAMESPACE
    # Range reads of the workbook hang.
    assert source["discovery"]["force_download"] is True


def test_ucdp_peace_agreements_discovery_sql_is_safe_and_reads_one_workbook() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]
    assert discover_sql.count(";") == 1
    assert not set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower())) & BLOCKED_TOKENS

    path = _path()
    assert ";" not in path
    assert path.count("read_xlsx(") == 1
    assert READ_XLSX in path


def test_ucdp_peace_agreements_facade_types_match_the_column_hints() -> None:
    relation = _facade_over()
    assert relation.columns == list(_table()["columns_hint"])

    for column, column_type in zip(relation.columns, relation.types):
        expected = "DATE" if column in DATE_COLUMNS else "VARCHAR" if column in TEXT_COLUMNS else "BIGINT"
        assert str(column_type) == expected, column


def test_ucdp_peace_agreements_facade_reads_the_end_flag_and_missing_codes() -> None:
    for published, ended in (("True", 1), ("False", 0), ("", None)):
        assert _facade_over(ended=published).project("ended").fetchall() == [(ended,)]

    assert _facade_over(termdur="-99").project("termdur, duration").fetchall() == [(None, None)]
    assert _facade_over(termdur="3").project("termdur").fetchall() == [(3,)]
    # -1 is not the documented missing code, so it stays visible.
    assert _facade_over(inclusive="-1").project("inclusive").fetchall() == [(-1,)]


def test_ucdp_peace_agreements_facade_trims_text_and_turns_blanks_into_null() -> None:
    row = _facade_over(
        pa_name="The Taif Agreement ",
        pa_comment="Full peace agreement \n\nSigned in Taif. \n",
        actor_name="RCD-ML , RCD, MLC ",
        c_3rd=" ",
    )
    assert row.project("pa_name, pa_comment, actor_name, c_3rd").fetchall() == [
        ("The Taif Agreement", "Full peace agreement \n\nSigned in Taif.", "RCD-ML, RCD, MLC", None)
    ]


def test_ucdp_peace_agreements_group_flags_name_their_provisions() -> None:
    hints = _table()["columns_hint"]
    for group, provisions in PROVISION_GROUPS.items():
        assert f"({', '.join(provisions)})" in hints[group]
        assert set(provisions) <= set(hints)


def test_ucdp_peace_agreements_validation_pair_reads_the_same_file_as_the_facade() -> None:
    table = _table()
    [validation] = table["validations"]
    direct, odd = validation["direct_sql"], validation["odd_sql"]

    assert table["ref"] == validation["id"] == REF
    assert validation["compare"] == "exact"
    assert READ_XLSX in direct
    assert "SET force_download = true;" in direct
    assert f"FROM {REF}\n" in odd
    assert "force_download" not in odd
    for sql in (direct, odd):
        assert "ORDER BY paid\nLIMIT 10;" in sql


def test_ucdp_peace_agreements_warnings_cover_the_traps() -> None:
    warnings = "\n".join(_table()["warnings"])
    for trap in ("1975-2021", "ended = NULL", "distinct procID", "string_split(dyad_id", "Split the id columns", "greatest()", "ISO 3166"):
        assert trap in warnings
    assert "not a length of time" in _table()["columns_hint"]["duration"]
