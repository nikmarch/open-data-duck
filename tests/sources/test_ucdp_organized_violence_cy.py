from __future__ import annotations

import json
import re
from pathlib import Path

import duckdb

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "ucdp.organized-violence-cy"
NAMESPACE = "odd.ucdp_ovcy.x26_1"
ZIP_URL = "https://ucdp.uu.se/downloads/organizedviolencecy/organizedviolencecy-261-csv.zip"
MEMBER_PATH = f"zip://{ZIP_URL}/OrganizedViolenceCYDataSet26_1.csv"
BLOCKED_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
    "getvariable", "current_setting", "duckdb_settings", "duckdb_secrets",
}
# Every list-valued column: semicolon-separated dyad ids/names, or the literal 'NO_DYAD'.
LIST_COLUMNS = (
    "sb_dyad_ids", "sb_dyad_names", "sb_intrastate_dyad_ids", "sb_intrastate_dyad_names",
    "sb_interstate_dyad_ids", "sb_interstate_dyad_names", "ns_dyad_ids", "ns_dyad_names",
    "os_dyad_ids", "os_dyad_names",
)
HEADLINE_COLUMNS = (
    "sb_total_deaths_best", "ns_total_deaths_best", "os_total_deaths_best",
    "cumulative_total_deaths_in_orgvio_best",
)


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _discovery_rows() -> list[tuple]:
    discover_sql = _source()["discovery"]["discover_sql"]
    return duckdb.connect().execute(discover_sql.rstrip().rstrip(";")).fetchall()


def _columns() -> dict[str, str]:
    [row] = _discovery_rows()
    return json.loads(row[4])["columns"]


def test_ucdp_ovcy_is_a_pinned_26_1_cc_by_zipfs_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["categories"] == ["conflict-humanitarian"]
    assert source["geography"] == [{"level": "global"}]
    assert source["requirements"] == {"duckdb_extensions": [{"name": "zipfs", "repository": "community"}]}
    assert source["license_url"] == "https://creativecommons.org/licenses/by/4.0/"
    assert "version 26.1" in source["attribution"]
    assert "CC BY 4.0" in source["attribution"]
    assert "Davies" in source["attribution"]
    assert source["release"]["latest"]["method"] == "static-zip-member"
    assert source["release"]["latest"]["url"] == ZIP_URL
    assert source["release"]["latest"]["source_release"] == "26.1"
    assert source["discovery"]["namespace"] == NAMESPACE
    assert [table["id"] for table in source["tables"]] == ["country_years"]
    for legacy_field in ("duckdb", "description", "homepage", "ai", "tags", "topics"):
        assert legacy_field not in source


def test_ucdp_ovcy_validation_pair_reads_the_same_zip_member_as_the_facade() -> None:
    [table] = _source()["tables"]
    [validation] = table["validations"]
    columns = _columns()

    assert table["ref"] == f"{NAMESPACE}.country_years"
    assert table["rows_estimate"] == 7132
    assert validation["id"] == table["ref"]
    assert validation["release"] == "x26_1"
    assert validation["source_release"] == "26.1"
    assert validation["compare"] == "exact"
    assert validation["limit"] == 10
    assert validation["order_by"] == ["cumulative_total_deaths_in_orgvio_best DESC", "country_id"]
    assert f"'{MEMBER_PATH}'" in validation["direct_sql"]
    assert "INSTALL zipfs FROM community" in validation["direct_sql"]
    assert "WHERE year = 2025" in validation["direct_sql"]
    assert "WHERE year = 2025" in validation["odd_sql"]
    assert f"FROM {table['ref']}" in validation["odd_sql"]
    assert "read_csv" not in validation["odd_sql"]
    assert "zipfs" not in validation["odd_sql"]
    for column, column_type in columns.items():
        assert f"'{column}': '{column_type}'" in validation["direct_sql"]


def test_ucdp_ovcy_discovery_row_is_safe_and_pins_every_column() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]

    tokens = set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower()))
    assert not tokens & BLOCKED_TOKENS
    assert discover_sql.count(";") == 1

    [(name, reader, path, layer, reader_options)] = _discovery_rows()
    assert (name, reader, path, layer) == ("country_years", "read_csv", MEMBER_PATH, None)
    assert json.loads(reader_options)["header"] is True

    columns = _columns()
    assert len(columns) == 74
    assert list(columns)[:5] == ["country", "country_id", "year", "region", "govt_name"]
    assert list(columns)[-1] == "Version"
    assert (columns["country"], columns["region"], columns["govt_name"]) == ("VARCHAR",) * 3
    assert (columns["country_id"], columns["year"]) == ("BIGINT", "BIGINT")
    for column in LIST_COLUMNS:
        assert columns[column] == "VARCHAR"
    # Upstream sniffs Version as DOUBLE (26.1); pin it so the version string survives.
    assert columns["Version"] == "VARCHAR"
    # Every flag, count and death column is an integer.
    for column, column_type in columns.items():
        if column in ("country", "region", "govt_name", "Version") or column in LIST_COLUMNS:
            continue
        assert column_type == "BIGINT", column
    for column in HEADLINE_COLUMNS:
        assert columns[column] == "BIGINT"
        assert columns[column.replace("_best", "_low")] == "BIGINT"
        assert columns[column.replace("_best", "_high")] == "BIGINT"


def test_ucdp_ovcy_columns_hint_matches_reader_and_warns_about_scope() -> None:
    [table] = _source()["tables"]
    assert list(table["columns_hint"]) == list(_columns())

    warnings = "\n".join(table["warnings"])
    folded = warnings.casefold()
    assert "*_best" in warnings
    assert "country where they occurred" in folded
    assert "interstate" in folded
    assert "semicolon-separated" in folded
    assert "no_dyad" in folded
    assert "*_exist" in warnings
    assert "gleditsch-ward" in folded
    assert "rwanda 1994" in folded
    assert "26.1" in warnings
    assert '"Version"' in warnings
    for sibling in ("ucdp.acd", "ucdp.nsos", "ucdp.ged"):
        assert sibling in warnings

    ask_for = "\n".join(table["ask_for"]).casefold()
    assert "country" in ask_for
    assert "year" in ask_for
    assert "violence type" in ask_for
