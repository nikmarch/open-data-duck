from __future__ import annotations

import json
import re
from pathlib import Path

import duckdb

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "ucdp.nsos"
NAMESPACE = "odd.ucdp_nsos.x26_1"
NONSTATE_ZIP_URL = "https://ucdp.uu.se/downloads/nsos/ucdp-nonstate-261-csv.zip"
ONESIDED_ZIP_URL = "https://ucdp.uu.se/downloads/nsos/ucdp-onesided-261-csv.zip"
MEMBER_PATHS = {
    "nonstate_conflicts": f"zip://{NONSTATE_ZIP_URL}/NonState_v26_1.csv",
    "onesided_violence": f"zip://{ONESIDED_ZIP_URL}/OneSided_v26_1.csv",
}
BLOCKED_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
    "getvariable", "current_setting", "duckdb_settings", "duckdb_secrets",
}
ESTIMATE_COLUMNS = ("best_fatality_estimate", "low_fatality_estimate", "high_fatality_estimate")


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _discovery_rows() -> dict[str, tuple]:
    discover_sql = _source()["discovery"]["discover_sql"]
    rows = duckdb.connect().execute(discover_sql.rstrip().rstrip(";")).fetchall()
    return {row[0]: row for row in rows}


def _columns(table_id: str) -> dict[str, str]:
    return json.loads(_discovery_rows()[table_id][4])["columns"]


def test_ucdp_nsos_is_a_pinned_26_1_cc_by_zipfs_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["requirements"] == {"duckdb_extensions": [{"name": "zipfs", "repository": "community"}]}
    assert source["license_url"] == "https://creativecommons.org/licenses/by/4.0/"
    assert "version 26.1" in source["attribution"]
    assert "CC BY 4.0" in source["attribution"]
    assert "Sundberg" in source["attribution"]
    assert "Hultman" in source["attribution"]
    assert source["release"]["latest"]["url"] == NONSTATE_ZIP_URL
    assert source["release"]["latest"]["source_release"] == "26.1"
    assert source["discovery"]["namespace"] == NAMESPACE
    assert [table["id"] for table in source["tables"]] == ["nonstate_conflicts", "onesided_violence"]
    for legacy_field in ("duckdb", "description", "homepage", "ai", "tags", "topics"):
        assert legacy_field not in source


def test_ucdp_nsos_validation_pairs_read_the_same_zip_members_as_the_facade() -> None:
    for table in _source()["tables"]:
        [validation] = table["validations"]
        columns = _columns(table["id"])

        assert table["ref"] == f"{NAMESPACE}.{table['id']}"
        assert validation["id"] == table["ref"]
        assert validation["release"] == "x26_1"
        assert validation["source_release"] == "26.1"
        assert validation["compare"] == "exact"
        assert validation["limit"] == 5
        assert validation["order_by"][0] == "best_fatality_estimate DESC"
        assert f"'{MEMBER_PATHS[table['id']]}'" in validation["direct_sql"]
        assert "INSTALL zipfs FROM community" in validation["direct_sql"]
        assert f"FROM {table['ref']}" in validation["odd_sql"]
        assert "read_csv" not in validation["odd_sql"]
        assert "zipfs" not in validation["odd_sql"]
        for column, column_type in columns.items():
            assert f"'{column}': '{column_type}'" in validation["direct_sql"]


def test_ucdp_nsos_discovery_rows_are_safe_and_pin_every_column() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]

    tokens = set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower()))
    assert not tokens & BLOCKED_TOKENS
    assert discover_sql.count(";") == 1

    rows = _discovery_rows()
    assert set(rows) == set(MEMBER_PATHS)
    for name, (_, reader, path, layer, reader_options) in rows.items():
        assert (reader, path, layer) == ("read_csv", MEMBER_PATHS[name], None)
        assert json.loads(reader_options)["header"] is True

    nonstate = _columns("nonstate_conflicts")
    onesided = _columns("onesided_violence")
    assert len(nonstate) == 32
    assert len(onesided) == 17
    for columns in (nonstate, onesided):
        assert (columns["conflict_id"], columns["dyad_id"], columns["year"]) == ("BIGINT",) * 3
        assert all(columns[name] == "BIGINT" for name in ESTIMATE_COLUMNS)
        # Multi-country rows carry comma-separated lists like 'Guatemala, Mexico' or '90, 70'.
        for name in ("location", "gwno_location", "region", "version"):
            assert columns[name] == "VARCHAR"
    for name in ("side_a_components", "side_b_components", "gwno_a_2nd", "gwno_b_2nd"):
        assert nonstate[name] == "VARCHAR"
    assert (nonstate["side_a_id"], nonstate["side_b_id"], nonstate["org"]) == ("BIGINT",) * 3
    assert (nonstate["start_date"], nonstate["start_date2"], nonstate["ep_end_date"]) == ("DATE",) * 3
    assert (onesided["actor_id"], onesided["is_government_actor"]) == ("BIGINT", "BIGINT")
    assert (onesided["coalition_components"], onesided["gwnoa"]) == ("VARCHAR", "VARCHAR")


def test_ucdp_nsos_columns_hint_matches_reader_and_warns_about_scope() -> None:
    for table in _source()["tables"]:
        assert list(table["columns_hint"]) == list(_columns(table["id"]))
        warnings = "\n".join(table["warnings"]).casefold()
        assert "best_fatality_estimate" in warnings
        assert "comma-separated" in warnings
        assert "gleditsch-ward" in warnings
        assert "26.1" in warnings
        assert "do not split" in warnings

    nonstate, onesided = _source()["tables"]
    assert "ucdp.acd" in "\n".join(nonstate["warnings"])
    assert "onesided_violence" in "\n".join(nonstate["warnings"])
    assert "rwanda 1994" in "\n".join(onesided["warnings"]).casefold()
    assert "nonstate_conflicts" in "\n".join(onesided["warnings"])
