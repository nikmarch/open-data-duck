from __future__ import annotations

import re
from pathlib import Path

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "doaj.journals"
NAMESPACE = "odd.doaj.latest"
CSV_URL = "https://doaj.org/csv"
BLOCKED_SOURCE_SQL_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
}


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def test_doaj_is_a_cc0_latest_csv_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["license_url"] == "https://doaj.org/terms/"
    assert "CC0" in source["attribution"]
    assert "DOAJ" in source["authority"]
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["release"]["latest"]["url"] == CSV_URL
    assert source["discovery"]["namespace"] == NAMESPACE
    assert [table["id"] for table in source["tables"]] == ["journals"]


def test_doaj_uses_stable_url_not_presigned_redirect() -> None:
    source = _source()
    text = Path("registry/sources/doaj.journals.yml").read_text()

    assert "X-Amz" not in text
    assert "doaj_journalcsv_" not in text
    discover_sql = source["discovery"]["discover_sql"]
    assert "'read_csv' AS reader" in discover_sql
    assert f"'{CSV_URL}' AS path" in discover_sql
    assert discover_sql.count(";") == 1
    tokens = set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower()))
    assert not tokens & BLOCKED_SOURCE_SQL_TOKENS


def test_doaj_journals_validation_pair_matches_issue() -> None:
    table = _source()["tables"][0]
    validation = table["validations"][0]

    assert table["ref"] == f"{NAMESPACE}.journals"
    assert validation["id"] == table["ref"]
    assert validation["release"] == "latest"
    assert validation["compare"] == "exact"
    assert validation["order_by"] == ["Journal title"]
    assert validation["limit"] == 5
    assert f"read_csv('{CSV_URL}', header = true)" in validation["direct_sql"]
    assert f"FROM {table['ref']}" in validation["odd_sql"]
    assert "read_csv" not in validation["odd_sql"]
    for sql_field in ("direct_sql", "odd_sql"):
        sql = validation[sql_field]
        assert "\"Country of publisher\" = 'Iceland'" in sql
        assert 'CAST("Added on Date" AS VARCHAR) AS added_on' in sql
        assert 'ORDER BY "Journal title"' in sql
        assert "LIMIT 5" in sql


def test_doaj_table_hints_and_warnings() -> None:
    table = _source()["tables"][0]

    for column in ["Journal title", "Journal EISSN (online version)", "Country of publisher", "APC", "APC amount", "Added on Date"]:
        assert column in table["columns_hint"]
    warnings = "\n".join(table["warnings"]).casefold()
    assert "presigned" in warnings
    assert "30 days" in warnings
    assert "23,731" in warnings
