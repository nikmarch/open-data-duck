from __future__ import annotations

import re
from pathlib import Path

import duckdb

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
BLOCKED_SOURCE_SQL_TOKENS = {
    "attach",
    "detach",
    "load",
    "install",
    "create",
    "drop",
    "alter",
    "insert",
    "update",
    "delete",
    "copy",
    "export",
    "import",
    "call",
    "pragma",
    "set",
    "reset",
    "vacuum",
    "checkpoint",
}


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == "openfda.drug-event-reports")


def test_openfda_drug_event_reports_declares_bounded_flattened_facade() -> None:
    source = _source()
    table = source["tables"][0]
    validation = table["validations"][0]
    metadata = "\n".join(
        [
            source["name"],
            source["authority"],
            source["attribution"],
            table["description"],
            "\n".join(table.get("ask_for", [])),
            "\n".join(table.get("warnings", [])),
            "\n".join(table.get("columns_hint", {}).values()),
            validation["direct_sql"],
            validation["odd_sql"],
            source["discovery"]["discover_sql"],
        ]
    ).casefold()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["authority"] == "U.S. Food and Drug Administration openFDA"
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["release"]["latest"] == {
        "method": "static-openfda-api-sample",
        "url": "https://api.fda.gov/drug/event.json",
    }
    assert source["discovery"]["namespace"] == "odd.openfda_drug_event_reports.latest"
    assert "'sql' AS reader" in source["discovery"]["discover_sql"]
    assert "unnest(results) AS report" in source["discovery"]["discover_sql"]
    assert table["id"] == "drug_event_reports"
    assert table["ref"] == "odd.openfda_drug_event_reports.latest.drug_event_reports"
    assert validation["id"] == table["ref"]
    assert "read_json_auto('https://api.fda.gov/drug/event.json?sort=receivedate:asc&limit=5')" in validation[
        "direct_sql"
    ]
    assert f"FROM {table['ref']}" in validation["odd_sql"]

    for fragment in [
        "adverse event reporting system",
        "date window",
        "keyless access can be rate-limited",
        "nested arrays",
        "first-drug and first-reaction fields only",
        "do not establish causation",
        "first_drug",
        "first_reaction",
    ]:
        assert fragment in metadata


def test_openfda_drug_event_reports_discover_sql_is_source_sql_safe() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]
    assert ";" not in discover_sql.strip().rstrip(";")
    tokens = set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower()))
    assert not tokens & BLOCKED_SOURCE_SQL_TOKENS

    con = duckdb.connect()
    name, reader, path = con.execute(discover_sql).fetchone()
    assert (name, reader) == ("drug_event_reports", "sql")
    assert ";" not in path
    assert "read_json_auto('https://api.fda.gov/drug/event.json?sort=receivedate:asc&limit=5')" in path
    assert "ORDER BY receivedate, safetyreportid" in path
