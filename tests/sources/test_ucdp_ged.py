from __future__ import annotations

import json
import re
from pathlib import Path

import duckdb

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "ucdp.ged"
NAMESPACE = "odd.ucdp_ged.x26_1"
ZIP_URL = "https://ucdp.uu.se/downloads/ged/ged261-csv.zip"
MEMBER_PATH = f"zip://{ZIP_URL}/GEDEvent_v26_1.csv"
BLOCKED_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
    "getvariable", "current_setting", "duckdb_settings", "duckdb_secrets",
}


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _discovery_rows() -> list[tuple]:
    discover_sql = _source()["discovery"]["discover_sql"]
    return duckdb.connect().execute(discover_sql.rstrip().rstrip(";")).fetchall()


def test_ucdp_ged_is_a_pinned_26_1_cc_by_zipfs_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["requirements"] == {"duckdb_extensions": [{"name": "zipfs", "repository": "community"}]}
    assert source["license_url"] == "https://creativecommons.org/licenses/by/4.0/"
    assert "version 26.1" in source["attribution"]
    assert "CC BY 4.0" in source["attribution"]
    assert "Sundberg" in source["attribution"]
    assert source["release"]["latest"]["url"] == ZIP_URL
    assert source["discovery"]["namespace"] == NAMESPACE
    assert [table["id"] for table in source["tables"]] == ["events"]
    for legacy_field in ("duckdb", "description", "homepage", "ai", "tags", "topics"):
        assert legacy_field not in source


def test_ucdp_ged_validation_pair_reads_the_same_zip_member_as_the_facade() -> None:
    [table] = _source()["tables"]
    [validation] = table["validations"]
    columns = json.loads(_discovery_rows()[0][4])["columns"]

    assert table["ref"] == f"{NAMESPACE}.events"
    assert validation["id"] == table["ref"]
    assert validation["release"] == "x26_1"
    assert validation["source_release"] == "26.1"
    assert validation["compare"] == "exact"
    assert validation["limit"] == 5
    assert f"'{MEMBER_PATH}'" in validation["direct_sql"]
    assert "INSTALL zipfs FROM community" in validation["direct_sql"]
    assert f"FROM {table['ref']}" in validation["odd_sql"]
    assert "read_csv" not in validation["odd_sql"]
    assert "zipfs" not in validation["odd_sql"]
    for column, column_type in columns.items():
        assert f"'{column}': '{column_type}'" in validation["direct_sql"]


def test_ucdp_ged_discovery_row_is_safe_and_pins_every_column() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]

    tokens = set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower()))
    assert not tokens & BLOCKED_TOKENS
    assert discover_sql.count(";") == 1

    [(name, reader, path, layer, reader_options)] = _discovery_rows()
    assert (name, reader, path, layer) == ("events", "read_csv", MEMBER_PATH, None)
    options = json.loads(reader_options)
    assert options["header"] is True
    columns = options["columns"]
    assert len(columns) == 49
    # 95 events carry several Gleditsch-Ward codes like '2;200;900'; the sniffer guesses BIGINT.
    assert (columns["gwnoa"], columns["gwnob"]) == ("VARCHAR", "VARCHAR")
    assert (columns["date_start"], columns["date_end"]) == ("TIMESTAMP", "TIMESTAMP")
    assert columns["best"] == "BIGINT"


def test_ucdp_ged_columns_hint_matches_reader_and_warns_about_estimates() -> None:
    [table] = _source()["tables"]
    columns = json.loads(_discovery_rows()[0][4])["columns"]

    assert list(table["columns_hint"]) == list(columns)
    warnings = "\n".join(table["warnings"]).casefold()
    assert "best" in warnings and "low and high" in warnings
    assert "where_prec" in warnings
    assert "candidate" in warnings
