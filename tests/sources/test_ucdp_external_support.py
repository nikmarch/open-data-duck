from __future__ import annotations

import re
from pathlib import Path

import duckdb

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "ucdp.external-support"
NAMESPACE = "odd.ucdp_esd.x18_1"
BASE_URL = "https://ucdp.uu.se/downloads/extsup/ESD/ucdp-esd-{}-181.xlsx"
URLS = {
    "triad_years": BASE_URL.format("ty"),
    "actor_years": BASE_URL.format("ay"),
    "dyad_years": BASE_URL.format("dy"),
}
SUPPORT_TYPES = "xpywmtfilou"
TEXT_COLUMNS = {
    "actor_name", "oppo_name", "side_a", "side_b", "dyad_name", "location", "country_a", "country_b",
    "ext_name", "ext_coalition_name",
}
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


def _read_xlsx(table_id: str) -> str:
    return f"read_xlsx('{URLS[table_id]}', all_varchar = true)"


def _facade_over(table_id: str, **values: str) -> duckdb.DuckDBPyRelation:
    """Run the facade SQL over one fixture row shaped like the all-VARCHAR workbook."""
    row = {
        column: ("" if column in TEXT_COLUMNS else "0") for column in _tables()[table_id]["columns_hint"]
    } | values
    cells = ", ".join(f"CAST('{value}' AS VARCHAR) AS {column}" for column, value in row.items())
    return duckdb.connect().sql(_paths()[table_id].replace(_read_xlsx(table_id), f"(SELECT {cells})"))


def test_ucdp_esd_is_a_pinned_cc_by_xlsx_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["license_url"] == "https://creativecommons.org/licenses/by/4.0/"
    assert "version 18.1" in source["attribution"]
    assert "Meier" in source["attribution"]
    assert "Changes:" in source["attribution"]
    assert source["requirements"] == {"duckdb_extensions": ["httpfs", "excel"]}
    assert source["release"]["latest"]["url"] == URLS["triad_years"]
    assert source["discovery"]["namespace"] == NAMESPACE
    # Range reads of the workbooks do not finish in a useful time.
    assert source["discovery"]["force_download"] is True
    assert list(_tables()) == list(URLS)


def test_ucdp_esd_discovery_sql_is_safe_and_reads_one_workbook_per_table() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]
    assert discover_sql.count(";") == 1
    assert not set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower())) & BLOCKED_TOKENS

    paths = _paths()
    assert set(paths) == set(URLS)
    for table_id, path in paths.items():
        assert ";" not in path
        assert path.count("read_xlsx(") == 1
        assert _read_xlsx(table_id) in path


def test_ucdp_esd_facade_types_match_the_column_hints() -> None:
    for table_id, table in _tables().items():
        relation = _facade_over(table_id)
        assert relation.columns == list(table["columns_hint"])

        text = TEXT_COLUMNS | (set() if table_id == "triad_years" else {"ext_id"})
        for column, column_type in zip(relation.columns, relation.types):
            assert str(column_type) == ("VARCHAR" if column in text else "BIGINT"), column

        suffixes = [""] if table_id == "triad_years" else ["", "_s", "_ns", "_count", "_count_s", "_count_ns"]
        for support_type in SUPPORT_TYPES:
            for suffix in suffixes:
                assert f"ext_{support_type}{suffix}" in relation.columns


def test_ucdp_esd_facade_trims_names_and_turns_blanks_into_null() -> None:
    triads = _facade_over("triad_years", actor_name="al-Qaida ", ext_name="", ext_coalition_name=" ")
    assert triads.project("actor_name, ext_name, ext_coalition_name").fetchall() == [("al-Qaida", None, None)]

    for table_id in ("actor_years", "dyad_years"):
        supported = _facade_over(table_id, ext_id="771,234", ext_name="al-Qaida ,Interahamwe, ex-FAR")
        assert supported.project("ext_id, ext_name").fetchall() == [("771,234", "al-Qaida,Interahamwe, ex-FAR")]
        unsupported = _facade_over(table_id, ext_id="", ext_name="")
        assert unsupported.project("ext_id, ext_name").fetchall() == [(None, None)]


def test_ucdp_esd_validation_pairs_read_the_same_files_as_the_facade() -> None:
    for table_id, table in _tables().items():
        [validation] = table["validations"]
        direct, odd = validation["direct_sql"], validation["odd_sql"]

        assert table["ref"] == f"{NAMESPACE}.{table_id}"
        assert validation["id"] == table["ref"]
        assert validation["compare"] == "exact"
        assert _read_xlsx(table_id) in direct
        assert "SET force_download = true;" in direct
        assert f"FROM {table['ref']}\n" in odd
        assert "force_download" not in odd
        for sql in (direct, odd):
            assert f"ORDER BY {', '.join(validation['order_by'])}\nLIMIT {validation['limit']};" in sql

    # Rows naming a government as supporter must show whether the claim is confirmed.
    [triads] = _tables()["triad_years"]["validations"]
    assert "ext_alleged" in triads["odd_sql"]


def test_ucdp_esd_warnings_cover_the_traps() -> None:
    traps = {
        "triad_years": ("ext_sup = 1", "ext_alleged", "distinct ext_id", "active = 1", "ext_coalition", "1975-2017"),
        "actor_years": ("confirmed", "ext_count_s > 0", "Split ext_id", "active = 1", "1975-2017"),
        "dyad_years": ("which side", "confirmed", "counted twice", "gwno_b", "Split ext_id", "1975-2017"),
    }
    for table_id, table in _tables().items():
        warnings = "\n".join(table["warnings"])
        for trap in traps[table_id]:
            assert trap in warnings
    assert "ext_alleged = 1" in _tables()["triad_years"]["description"]
