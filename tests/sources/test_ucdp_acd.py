from __future__ import annotations

import json
import re
from pathlib import Path

import duckdb

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "ucdp.acd"
NAMESPACE = "odd.ucdp_acd.x26_1"
ACD_ZIP_URL = "https://ucdp.uu.se/downloads/ucdpprio/ucdp-prio-acd-261-csv.zip"
BRD_ZIP_URL = "https://ucdp.uu.se/downloads/brd/ucdp-brd-conf-261-csv.zip"
MEMBER_PATHS = {
    "conflicts": f"zip://{ACD_ZIP_URL}/UcdpPrioConflict_v26_1.csv",
    "battle_deaths": f"zip://{BRD_ZIP_URL}/BattleDeaths_v26_1_conf.csv",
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


def test_ucdp_acd_is_a_pinned_26_1_cc_by_zipfs_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["requirements"] == {"duckdb_extensions": [{"name": "zipfs", "repository": "community"}]}
    assert source["license_url"] == "https://creativecommons.org/licenses/by/4.0/"
    assert "version 26.1" in source["attribution"]
    assert "CC BY 4.0" in source["attribution"]
    assert "Gleditsch" in source["attribution"]
    assert source["release"]["latest"]["url"] == ACD_ZIP_URL
    assert source["discovery"]["namespace"] == NAMESPACE
    assert [table["id"] for table in source["tables"]] == ["conflicts", "battle_deaths"]
    for legacy_field in ("duckdb", "description", "homepage", "ai", "tags", "topics"):
        assert legacy_field not in source


def test_ucdp_acd_validation_pairs_read_the_same_zip_members_as_the_facade() -> None:
    for table in _source()["tables"]:
        [validation] = table["validations"]
        columns = _columns(table["id"])

        assert table["ref"] == f"{NAMESPACE}.{table['id']}"
        assert validation["id"] == table["ref"]
        assert validation["release"] == "x26_1"
        assert validation["source_release"] == "26.1"
        assert validation["compare"] == "exact"
        assert f"'{MEMBER_PATHS[table['id']]}'" in validation["direct_sql"]
        assert "INSTALL zipfs FROM community" in validation["direct_sql"]
        assert f"FROM {table['ref']}" in validation["odd_sql"]
        assert "read_csv" not in validation["odd_sql"]
        assert "zipfs" not in validation["odd_sql"]
        for column, column_type in columns.items():
            assert f"'{column}': '{column_type}'" in validation["direct_sql"]


def test_ucdp_acd_discovery_rows_are_safe_and_pin_every_column() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]

    tokens = set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower()))
    assert not tokens & BLOCKED_TOKENS
    assert discover_sql.count(";") == 1

    rows = _discovery_rows()
    assert set(rows) == set(MEMBER_PATHS)
    for name, (_, reader, path, layer, reader_options) in rows.items():
        assert (reader, path, layer) == ("read_csv", MEMBER_PATHS[name], None)
        assert json.loads(reader_options)["header"] is True

    conflicts = _columns("conflicts")
    battle_deaths = _columns("battle_deaths")
    assert len(conflicts) == 28
    assert len(battle_deaths) == 25
    # Multi-party rows carry comma-separated lists like '1, 3' or '630, 645'.
    for columns in (conflicts, battle_deaths):
        for name in ("side_a_id", "side_b_id", "gwno_a", "gwno_b", "gwno_loc", "region", "version"):
            assert columns[name] == "VARCHAR"
    assert battle_deaths["dyad_id"] == "VARCHAR"
    assert battle_deaths["gwno_battle"] == "VARCHAR"
    assert (conflicts["start_date"], conflicts["ep_end_date"]) == ("DATE", "DATE")
    assert (battle_deaths["bd_best"], battle_deaths["bd_low"], battle_deaths["bd_high"]) == ("BIGINT",) * 3


def test_ucdp_acd_columns_hint_matches_reader_and_warns_about_scope() -> None:
    for table in _source()["tables"]:
        assert list(table["columns_hint"]) == list(_columns(table["id"]))

    conflicts, battle_deaths = _source()["tables"]
    conflict_warnings = "\n".join(conflicts["warnings"]).casefold()
    assert "gleditsch-ward" in conflict_warnings
    assert "comma-separated" in conflict_warnings
    death_warnings = "\n".join(battle_deaths["warnings"]).casefold()
    assert "bd_low and bd_high" in death_warnings
    assert "state-based" in death_warnings
    assert "1989" in death_warnings
