from __future__ import annotations

from pathlib import Path

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SAMPLE_URL = "https://clinicaltrials.gov/api/v2/studies?format=csv&pageSize=100&query.cond=Hantavirus"
SELECTED_COLUMNS = ["nct_id", "study_status", "study_type", "phases", "enrollment", "sponsor"]
CSV_HEADER_ALIASES = {
    '"NCT Number" AS nct_id': "nct_id",
    '"Study Status" AS study_status': "study_status",
    '"Study Type" AS study_type': "study_type",
    "Phases AS phases": "phases",
    "Enrollment AS enrollment": "enrollment",
    "Sponsor AS sponsor": "sponsor",
    "Conditions AS conditions": "conditions",
    "Interventions AS interventions": "interventions",
    '"Last Update Posted" AS last_update_posted': "last_update_posted",
    "Locations AS locations": "locations",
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
    assert f"read_csv(''{SAMPLE_URL}'', header = true, all_varchar = true)" in source["discovery"]["discover_sql"]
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


def test_nih_clinicaltrials_facade_renames_csv_headers_to_snake_case() -> None:
    source = _load_source()
    discover_sql = source["discovery"]["discover_sql"]
    for alias in CSV_HEADER_ALIASES:
        assert alias in discover_sql
    assert "SELECT 'studies' AS name" in discover_sql
    # The nested facade SQL is a string literal inside discover_sql; it must stay a single statement.
    assert discover_sql.count(";") == 1
    assert "''" + SAMPLE_URL + "''" in discover_sql


def test_nih_clinicaltrials_columns_hint_cover_all_csv_columns() -> None:
    source = _load_source()
    columns_hint = source["tables"][0]["columns_hint"]
    assert len(columns_hint) == 30
    for column in SELECTED_COLUMNS + list(CSV_HEADER_ALIASES.values()):
        assert column in columns_hint
    # Every facade alias in discover_sql has a matching columns_hint entry, in the same order.
    discover_sql = source["discovery"]["discover_sql"]
    aliases = [
        line.strip().rstrip(",").split(" AS ")[-1]
        for line in discover_sql.splitlines()
        if " AS " in line and "AS name" not in line and "AS reader" not in line and "AS path" not in line
    ]
    assert aliases == list(columns_hint.keys())
