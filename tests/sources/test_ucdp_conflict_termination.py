from __future__ import annotations

import json
import re
from pathlib import Path

import duckdb

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "ucdp.conflict-termination"
NAMESPACE = "odd.ucdp_termination.x4_2024"
BASE_URL = "https://ucdp.uu.se/downloads/monadterm/UCDPConflictTerminationDataset_v4_2024"
PATHS = {
    "dyad_episodes": f"{BASE_URL}_Dyad.csv",
    "conflict_episodes": f"{BASE_URL}_Conflict.csv",
}
BLOCKED_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
    "getvariable", "current_setting", "duckdb_settings", "duckdb_secrets",
}


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _discovery_rows() -> dict[str, tuple]:
    discover_sql = _source()["discovery"]["discover_sql"]
    rows = duckdb.connect().execute(discover_sql.rstrip().rstrip(";")).fetchall()
    return {row[0]: row for row in rows}


def _columns(table_id: str) -> dict[str, str]:
    return json.loads(_discovery_rows()[table_id][4])["columns"]


def test_ucdp_termination_is_a_pinned_cc_by_csv_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["license_url"] == "https://creativecommons.org/licenses/by/4.0/"
    assert "version 4-2024" in source["attribution"]
    assert "Kreutz" in source["attribution"]
    assert source["release"]["latest"]["url"] == PATHS["dyad_episodes"]
    assert source["discovery"]["namespace"] == NAMESPACE
    assert [table["id"] for table in source["tables"]] == list(PATHS)


def test_ucdp_termination_validation_pairs_read_the_same_files_as_the_facade() -> None:
    for table in _source()["tables"]:
        [validation] = table["validations"]

        assert table["ref"] == f"{NAMESPACE}.{table['id']}"
        assert validation["id"] == table["ref"]
        assert validation["compare"] == "exact"
        assert f"'{PATHS[table['id']]}'" in validation["direct_sql"]
        assert f"FROM {table['ref']}" in validation["odd_sql"]
        for column, column_type in _columns(table["id"]).items():
            assert f"'{column}': '{column_type}'" in validation["direct_sql"]


def test_ucdp_termination_discovery_is_safe_and_pins_every_column() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]
    assert not set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower())) & BLOCKED_TOKENS
    assert discover_sql.count(";") == 1

    rows = _discovery_rows()
    assert set(rows) == set(PATHS)
    for name, (_, reader, path, layer, _) in rows.items():
        assert (reader, path, layer) == ("read_csv", PATHS[name], None)

    dyads = _columns("dyad_episodes")
    conflicts = _columns("conflict_episodes")
    assert (len(dyads), len(conflicts)) == (38, 36)
    # Lists like '1, 3' and date cells like '.' or two dates must stay text.
    for columns in (dyads, conflicts):
        for name in ("side_a_id", "side_b_id", "gwno_a", "gwno_b", "gwno_loc", "region", "version"):
            assert columns[name] == "VARCHAR"
    for name in ("d_ependdate", "d_cfiredate", "d_peagdate"):
        assert dyads[name] == "VARCHAR"
    assert conflicts["c_ependdate"] == "VARCHAR"


def test_ucdp_termination_hints_match_reader_and_warn_about_traps() -> None:
    tables = {table["id"]: table for table in _source()["tables"]}
    for table_id, table in tables.items():
        assert list(table["columns_hint"]) == list(_columns(table_id))

    dyad_warnings = "\n".join(tables["dyad_episodes"]["warnings"])
    for trap in ("d_epterm = 1", "year = 8", "try_cast", "d_epid", "2023 only"):
        assert trap in dyad_warnings
    conflict_warnings = "\n".join(tables["conflict_episodes"]["warnings"])
    for trap in ("c_epterm = 1", "try_cast", "c_epid", "2023 only"):
        assert trap in conflict_warnings
