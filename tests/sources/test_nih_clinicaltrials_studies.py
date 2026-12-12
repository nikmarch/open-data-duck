from __future__ import annotations

import re
from pathlib import Path

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SAMPLE_URL = "https://clinicaltrials.gov/api/v2/studies?format=csv&pageSize=100&query.cond=Hantavirus"
SELECTED_COLUMNS = ["nct_id", "study_status", "study_type", "phases", "enrollment", "sponsor"]
FACADE_COLUMNS = [
    "nct_id", "study_title", "study_url", "acronym", "study_status", "brief_summary", "study_results",
    "conditions", "interventions", "primary_outcome_measures", "secondary_outcome_measures",
    "other_outcome_measures", "sponsor", "collaborators", "sex", "age", "phases", "enrollment",
    "funder_type", "study_type", "study_design", "other_ids", "start_date", "primary_completion_date",
    "completion_date", "first_posted", "results_first_posted", "last_update_posted", "locations",
    "study_documents",
]
# Tokens ValidateSourceControlledSql rejects anywhere in discover_sql, even inside aliases or literals.
ENGINE_BLOCKED_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
}


def _load_source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == "nih.clinicaltrials.studies")


def test_nih_clinicaltrials_declares_bounded_csv_facade() -> None:
    source = _load_source()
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
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["license_url"] == "https://clinicaltrials.gov/about-site/terms-conditions"
    assert "retrieved <date>" in source["attribution"]
    assert source["release"]["latest"]["method"] == "static-clinicaltrials-api-csv-sample"
    assert source["release"]["latest"]["url"] == SAMPLE_URL
    assert source["discovery"]["namespace"] == "odd.nih_clinicaltrials.latest"
    assert "'sql' AS reader" in source["discovery"]["discover_sql"]
    assert f"read_csv(''{SAMPLE_URL}'', header = true, all_varchar = true, normalize_names = true)" in source["discovery"]["discover_sql"]
    assert table["id"] == "studies"
    assert table["ref"] == "odd.nih_clinicaltrials.latest.studies"
    assert any("query.cond" in item for item in table["ask_for"])
    assert any("x-next-page-token" in item for item in table["ask_for"])
    assert any("23 rows x 30 columns" in warning for warning in table["warnings"])
    assert any("x-next-page-token" in warning for warning in table["warnings"])
    assert any("international copyright" in warning for warning in table["warnings"])
    assert table["columns_hint"]["nct_id"].startswith("ClinicalTrials.gov registry identifier")
    assert validation["id"] == table["ref"]
    assert validation["compare"] == "exact"
    assert validation["order_by"] == ["nct_id"]
    assert validation["limit"] == 5
    assert "read_csv(" in validation["direct_sql"]
    assert f"'{SAMPLE_URL}'" in validation["direct_sql"]
    assert "header = true, all_varchar = true" in validation["direct_sql"]
    assert '"NCT Number" AS nct_id' in validation["direct_sql"]
    assert "FROM odd.nih_clinicaltrials.latest.studies" in validation["odd_sql"]
    for column in SELECTED_COLUMNS:
        assert column in validation["odd_sql"]
    for sql in (validation["direct_sql"], validation["odd_sql"]):
        assert "ORDER BY nct_id" in sql
        assert "LIMIT 5" in sql
    for fragment in [
        "clinicaltrials.gov",
        "nct number",
        "pipe-delimited",
        "hantavirus",
        "pagesize",
    ]:
        assert fragment in metadata


def test_nih_clinicaltrials_facade_normalizes_csv_headers_without_blocked_tokens() -> None:
    source = _load_source()
    discover_sql = source["discovery"]["discover_sql"]
    assert "normalize_names = true" in discover_sql
    assert "nct_number AS nct_id" in discover_sql
    assert '"Last Update Posted"' not in discover_sql
    # The native extension tokenizes discover_sql on every non-alphanumeric character and
    # rejects blocked keywords even inside quoted headers ("Last Update Posted" -> update).
    tokens = set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower()))
    assert not tokens & ENGINE_BLOCKED_TOKENS
    assert "SELECT 'studies' AS name" in discover_sql
    # The nested facade SQL is a string literal inside discover_sql; it must stay a single statement.
    assert discover_sql.count(";") == 1
    assert "''" + SAMPLE_URL + "''" in discover_sql


def test_nih_clinicaltrials_columns_hint_cover_all_csv_columns() -> None:
    source = _load_source()
    columns_hint = source["tables"][0]["columns_hint"]
    assert len(columns_hint) == 30
    for column in SELECTED_COLUMNS:
        assert column in columns_hint
    # Every facade column in discover_sql has a matching columns_hint entry, in the same order.
    discover_sql = source["discovery"]["discover_sql"]
    nested = discover_sql[discover_sql.index("'SELECT ") + len("'SELECT ") : discover_sql.index(" FROM read_csv(")]
    facade_columns = [
        item.strip().split(" AS ")[-1]
        for item in nested.replace("\n", " ").split(",")
        if item.strip()
    ]
    assert facade_columns == FACADE_COLUMNS
    assert facade_columns == list(columns_hint.keys())
