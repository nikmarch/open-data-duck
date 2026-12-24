from __future__ import annotations

import json
import re
from pathlib import Path

import duckdb

from odd.registry import load_registry

ROW_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "ucdp.candidate-events"
NAMESPACE = "odd.ucdp_candidate_events.x26_0_11"
CSV_URL = "https://ucdp.uu.se/downloads/candidateged/GEDEvent_v26_0_11.csv"
BLOCKED_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
    "getvariable", "current_setting", "duckdb_settings", "duckdb_secrets",
}
# The candidate file keeps the GED *_dset_id columns but fills them with
# provisional codes such as 2-XXX100, so they cannot be BIGINT here.
VARCHAR_DSET_IDS = ("conflict_dset_id", "dyad_dset_id", "side_a_dset_id", "side_b_dset_id")


def _source(source_id: str = SOURCE_ID) -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == source_id)


def _discovery_rows() -> list[tuple]:
    discover_sql = _source()["discovery"]["discover_sql"]
    return duckdb.connect().execute(discover_sql.rstrip().rstrip(";")).fetchall()


def _columns() -> dict[str, str]:
    return json.loads(_discovery_rows()[0][4])["columns"]


def test_ucdp_candidate_events_is_a_pinned_monthly_cc_by_csv_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["license_url"] == "https://creativecommons.org/licenses/by/4.0/"
    assert "version 26.0.11" in source["attribution"]
    assert "CC BY 4.0" in source["attribution"]
    assert "Hegre" in source["attribution"]
    assert "preliminary" in source["attribution"]
    assert source["release"]["latest"]["url"] == CSV_URL
    assert source["release"]["latest"]["source_release"] == "26.0.11"
    assert "resolve_sql" not in source["release"]["latest"]
    assert source["discovery"]["namespace"] == NAMESPACE
    assert [table["id"] for table in source["tables"]] == ["events"]
    for legacy_field in ("duckdb", "description", "homepage", "ai", "tags", "topics", "coverage", "cadence"):
        assert legacy_field not in source


def test_ucdp_candidate_events_validation_pair_reads_the_same_csv_as_the_facade() -> None:
    [table] = _source()["tables"]
    [validation] = table["validations"]
    columns = _columns()

    assert table["ref"] == f"{NAMESPACE}.events"
    assert validation["id"] == table["ref"]
    assert validation["release"] == "x26_0_11"
    assert validation["source_release"] == "26.0.11"
    assert validation["compare"] == "exact"
    assert validation["limit"] == 5
    assert validation["order_by"] == ["best DESC", "id"]
    assert f"read_csv('{CSV_URL}'" in validation["direct_sql"]
    assert "INSTALL httpfs; LOAD httpfs;" in validation["direct_sql"]
    assert "zipfs" not in validation["direct_sql"]
    assert validation["odd_sql"].startswith("LOAD open_data_duck;\nATTACH ':memory:' AS odd (TYPE open_data_duck);\n")
    assert f"FROM {table['ref']}" in validation["odd_sql"]
    assert "read_csv" not in validation["odd_sql"]
    for sql in (validation["direct_sql"], validation["odd_sql"]):
        assert "WHERE country = 'Sudan'" in sql
        assert "ORDER BY best DESC, id" in sql
        assert "LIMIT 5;" in sql
    for column, column_type in columns.items():
        assert f"'{column}': '{column_type}'" in validation["direct_sql"]


def test_ucdp_candidate_events_discovery_row_is_safe_and_pins_every_column() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]

    tokens = set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower()))
    assert not tokens & BLOCKED_TOKENS
    assert discover_sql.count(";") == 1

    [(name, reader, path, layer, reader_options)] = _discovery_rows()
    assert (name, reader, path, layer) == ("events", "read_csv", CSV_URL, None)
    options = json.loads(reader_options)
    assert options["header"] is True
    columns = options["columns"]
    assert len(columns) == 49
    assert all(columns[column] == "VARCHAR" for column in VARCHAR_DSET_IDS)
    assert (columns["gwnoa"], columns["gwnob"]) == ("VARCHAR", "VARCHAR")
    assert (columns["date_start"], columns["date_end"]) == ("TIMESTAMP", "TIMESTAMP")
    assert columns["code_status"] == "VARCHAR"
    assert columns["best"] == "BIGINT"


def test_ucdp_candidate_events_shares_the_ged_schema_except_provisional_dset_ids() -> None:
    """Same 49 column names and order as ucdp.ged; only the *_dset_id types differ."""
    candidate = _columns()
    ged_discover_sql = _source("ucdp.ged")["discovery"]["discover_sql"]
    ged = json.loads(duckdb.connect().execute(ged_discover_sql.rstrip().rstrip(";")).fetchall()[0][4])["columns"]

    assert list(candidate) == list(ged)
    differing = {column for column in candidate if candidate[column] != ged[column]}
    assert differing == set(VARCHAR_DSET_IDS)


def test_ucdp_candidate_events_pinned_reader_parses_a_candidate_shaped_file(tmp_path: Path) -> None:
    """Provisional XXX dset ids and semicolon GW codes survive because those columns are VARCHAR."""
    columns = _columns()
    sample = tmp_path / "GEDEvent_v26_0_11.csv"
    row = {column: "" for column in columns}
    row.update({
        "id": "651704", "relid": "AFG-2026-1-1-XXX700-33", "year": "2026", "active_year": "false",
        "code_status": "Check dyad", "type_of_violence": "1", "conflict_dset_id": "2-XXX100",
        "conflict_new_id": "333", "conflict_name": "Afghanistan: Government", "dyad_dset_id": "2-XXX100",
        "dyad_new_id": "14117", "dyad_name": "Government of Afghanistan - IS", "side_a_dset_id": "XXX100",
        "side_a_new_id": "130", "side_a": "Government of Afghanistan", "side_b_dset_id": "XXX100",
        "side_b_new_id": "234", "side_b": "IS", "number_of_sources": "1", "where_prec": "1",
        "latitude": "34.52813", "longitude": "69.17233", "geom_wkt": "POINT (69.17233 34.52813)",
        "priogrid_gid": "179539", "country": "Afghanistan", "country_id": "700", "region": "Asia",
        "event_clarity": "1", "date_prec": "1", "date_start": "2026-11-05 00:00:00.000",
        "date_end": "2026-11-05 00:00:00.000", "deaths_a": "0", "deaths_b": "3", "deaths_civilians": "0",
        "deaths_unknown": "0", "best": "3", "high": "3", "low": "3", "gwnoa": "700;2", "gwnob": "",
    })
    sample.write_text(",".join(columns) + "\n" + ",".join(row[column] for column in columns) + "\n")

    [(_, _, _, _, reader_options)] = _discovery_rows()
    local_options = json.loads(reader_options)
    columns_sql = ", ".join(f"'{name}': '{kind}'" for name, kind in local_options["columns"].items())
    rows = duckdb.connect().execute(
        f"SELECT id, code_status, conflict_dset_id, dyad_new_id, date_start::DATE::VARCHAR, best, gwnoa, gwnob "
        f"FROM read_csv('{sample}', header = true, columns = {{{columns_sql}}})"
    ).fetchall()
    assert rows == [(651704, "Check dyad", "2-XXX100", 14117, "2026-11-05", 3, "700;2", None)]


def test_ucdp_candidate_events_columns_hint_matches_reader_and_warns_about_preliminary_data() -> None:
    [table] = _source()["tables"]

    assert list(table["columns_hint"]) == list(_columns())
    assert "Clear" in table["columns_hint"]["code_status"]
    assert table["rows_estimate"] > 0
    assert ROW_DATE.fullmatch(table["rows_as_of"])
    assert table["rows_basis"] == "full"
    warnings = "\n".join(table["warnings"]).casefold()
    assert "preliminary" in warnings
    assert "ucdp.ged" in warnings
    assert "coding month" in warnings
    assert "quarterly" in warnings
    assert "code_status = 'clear'" in warnings
    assert "best" in warnings and "low and high" in warnings
    assert "where_prec" in warnings
    assert "26.0.11" in warnings and "every month" in warnings
    assert "varchar" in warnings and "union all" in warnings
    ask_for = "\n".join(table["ask_for"]).casefold()
    assert "code_status" in ask_for
    assert "type_of_violence" in ask_for


def test_ucdp_candidate_events_list_items_are_strings() -> None:
    [table] = _source()["tables"]
    for key in ("ask_for", "warnings"):
        items = table[key]
        assert isinstance(items, list) and items
        assert all(isinstance(item, str) and item.strip() for item in items), key
