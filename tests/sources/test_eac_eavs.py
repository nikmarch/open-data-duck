from __future__ import annotations

import json
import re
from pathlib import Path

from odd.registry import load_registry
from odd.source_coverage import classify_source, load_plan, source_categories


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "eac.eavs"
NAMESPACE = "odd.eac_eavs.x2024"

JURISDICTIONS_REF = f"{NAMESPACE}.jurisdictions"
POLICY_REF = f"{NAMESPACE}.policy_survey"
EAVS_URL = (
    "zip://https://www.eac.gov/sites/default/files/2026-02/2024_EAVS_for_Public_Release_nolabel_V2_csv.zip"
    "/2024_EAVS_for_Public_Release_nolabel_V2.csv"
)
POLICY_URL = (
    "zip://https://www.eac.gov/sites/default/files/2026-02/2024_Policy_Survey_for_Public_Release_nolabel_V2_csv.zip"
    "/2024_Policy_Survey_for_Public_Release_nolabel_V2.csv"
)
HEADLINE_ITEMS = ["A1a", "A1b", "A1c", "B1a", "C1a", "D1a", "E1a", "F1a", "F1b", "F1d", "F1f", "F1g"]

# Mirrors the native ValidateSourceControlledSql token blocklist for discover_sql.
BLOCKED_SQL_TOKENS = {
    "attach",
    "load",
    "install",
    "create",
    "update",
    "delete",
    "insert",
    "call",
    "set",
    "copy",
    "drop",
    "alter",
    "pragma",
    "export",
    "import",
}


def _load_source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _table(source: dict, table_id: str) -> dict:
    return next(table for table in source["tables"] if table["id"] == table_id)


def test_eac_eavs_source_is_public_domain_keyless_zip_csv() -> None:
    source = _load_source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["requirements"] == {"duckdb_extensions": ["httpfs", {"name": "zipfs", "repository": "community"}]}
    assert source["license_url"] == "https://www.usa.gov/government-works"
    assert "public domain" in source["attribution"].casefold()
    assert "Public Release V2" in source["attribution"]
    assert "Election Assistance Commission" in source["authority"]
    assert "Help America Vote Act" in source["authority"]
    assert source["release"]["latest"]["method"] == "static-zip-member"
    assert source["release"]["latest"]["url"].endswith("/2026-02/2024_EAVS_for_Public_Release_nolabel_V2_csv.zip")
    assert source["release"]["latest"]["source_release"] == "2024"
    assert "auth" not in source
    assert [table["id"] for table in source["tables"]] == ["jurisdictions", "policy_survey"]


def test_eac_eavs_discovery_reads_both_zip_members_with_read_csv() -> None:
    source = _load_source()
    discovery = source["discovery"]
    discover_sql = discovery["discover_sql"]

    assert discovery["namespace"] == NAMESPACE
    assert "'jurisdictions' AS name" in discover_sql
    assert "'policy_survey'" in discover_sql
    assert discover_sql.count("'read_csv'") == 2
    assert f"'{EAVS_URL}' AS path" in discover_sql
    assert f"'{POLICY_URL}'" in discover_sql
    assert discover_sql.count("UNION ALL") == 1
    assert discover_sql.strip().count(";") == 1 and discover_sql.strip().endswith(";")

    tokens = set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower()))
    assert not tokens & BLOCKED_SQL_TOKENS

    options = re.findall(r"'(\{.*?\})'", discover_sql)
    assert len(options) == 2
    assert all(json.loads(option) == {"header": True} for option in options)


def test_eac_eavs_jurisdictions_documents_sentinels_fips_and_codebook() -> None:
    source = _load_source()
    table = _table(source, "jurisdictions")
    validation = table["validations"][0]
    metadata = "\n".join(
        [
            table["description"],
            "\n".join(table["ask_for"]),
            "\n".join(table["warnings"]),
            "\n".join(table["columns_hint"].values()),
        ]
    ).casefold()

    assert table["ref"] == JURISDICTIONS_REF
    assert table["rows_estimate"] == 6461
    assert table["rows_basis"] == "full"
    assert list(table["columns_hint"])[:4] == ["FIPSCode", "Jurisdiction_Name", "State_Full", "State_Abbr"]
    for item in HEADLINE_ITEMS:
        assert item in table["columns_hint"]
        assert f"'{item} " in table["columns_hint"][item] or f"Codebook '{item}" in table["columns_hint"][item]
    assert "6,461" in table["description"] and "535 columns" in table["description"]

    assert any("-77" in warning and "-88" in warning and "-99" in warning and ">= 0" in warning for warning in table["warnings"])
    assert any("FIPSCode as VARCHAR" in warning and "'UOCAVA-ME'" in warning for warning in table["warnings"])
    assert any("2024_EAVS_Codebook.xlsx" in warning for warning in table["warnings"])
    assert any("medsl.elections_2024" in warning and "fec.campaign-finance-bulk" in warning for warning in table["warnings"])
    assert any("Public Release V2" in warning and "/sites/default/files/2026-02/" in warning for warning in table["warnings"])
    assert any("zipfs" in warning for warning in table["warnings"])
    assert any("Smoke sample" in warning and "6,461 rows" in warning for warning in table["warnings"])
    for fragment in [
        "uocava",
        "provisional",
        "polling place",
        "poll worker",
        "mail",
        "wisconsin",
        "alaska is one statewide row",
        "county-level rows end in '00000'",
        "turnout",
    ]:
        assert fragment in metadata

    assert validation["id"] == JURISDICTIONS_REF
    assert validation["release"] == "x2024"
    assert validation["source_release"] == "2024"
    assert validation["compare"] == "exact"
    assert validation["order_by"] == ["State_Abbr"]
    assert validation["limit"] == 3
    assert f"read_csv('{EAVS_URL}', header = true)" in validation["direct_sql"]
    assert "INSTALL zipfs FROM community" in validation["direct_sql"]
    assert f"FROM {JURISDICTIONS_REF}" in validation["odd_sql"]
    for sql in (validation["direct_sql"], validation["odd_sql"]):
        assert "sum(A1a) FILTER (WHERE A1a >= 0) AS total_registered" in sql
        assert "sum(F1a) FILTER (WHERE F1a >= 0) AS total_voters" in sql
        assert "WHERE State_Abbr IN ('DE', 'NV', 'WY')" in sql
        assert "ORDER BY State_Abbr" in sql
        assert "LIMIT 3" in sql


def test_eac_eavs_policy_survey_documents_answer_codes_and_join_key() -> None:
    source = _load_source()
    table = _table(source, "policy_survey")
    validation = table["validations"][0]
    metadata = "\n".join(
        [
            table["description"],
            "\n".join(table["ask_for"]),
            "\n".join(table["warnings"]),
            "\n".join(table["columns_hint"].values()),
        ]
    ).casefold()

    assert table["ref"] == POLICY_REF
    assert table["rows_estimate"] == 56
    assert table["rows_basis"] == "full"
    assert list(table["columns_hint"])[:2] == ["STATE", "STATE_FULL"]
    for question in ["Q9", "Q11", "Q24", "Q25", "Q27", "Q50"]:
        assert question in table["columns_hint"]
    assert "jurisdictions.State_Abbr" in table["columns_hint"]["STATE"]
    assert "512 columns" in table["description"]

    assert any("1 = Yes and 2 = No" in warning and "Never average the codes" in warning for warning in table["warnings"])
    assert any("-100" in warning and "-88" in warning for warning in table["warnings"])
    assert any("2024_Policy_Survey_Codebook.xlsx" in warning for warning in table["warnings"])
    assert any("STATE = jurisdictions.State_Abbr" in warning for warning in table["warnings"])
    assert any("zipfs" in warning and "/sites/default/files/2026-02/" in warning for warning in table["warnings"])
    assert any("Smoke sample" in warning and "56 rows" in warning for warning in table["warnings"])
    for fragment in ["same-day registration", "voter id", "drop box", "all-mail", "certification deadline"]:
        assert fragment in metadata

    assert validation["id"] == POLICY_REF
    assert validation["release"] == "x2024"
    assert validation["source_release"] == "2024"
    assert validation["compare"] == "exact"
    assert validation["order_by"] == ["STATE"]
    assert validation["limit"] == 4
    assert f"read_csv('{POLICY_URL}', header = true)" in validation["direct_sql"]
    assert f"FROM {POLICY_REF}" in validation["odd_sql"]
    for sql in (validation["direct_sql"], validation["odd_sql"]):
        assert "SELECT STATE, STATE_FULL, Q9, Q11, Q24, Q25, Q27, Q50" in sql
        assert "WHERE STATE IN ('AK', 'DE', 'NV', 'WY')" in sql
        assert "ORDER BY STATE" in sql
        assert "LIMIT 4" in sql


def test_eac_eavs_namespace_is_unique_and_classified_as_us_elections() -> None:
    registry = load_registry(REGISTRY_PATH)
    namespace_refs = [
        table["ref"]
        for source in registry["sources"]
        if (source.get("discovery") or {}).get("namespace") == NAMESPACE
        for table in source["tables"]
        if table.get("ref")
    ]
    assert sorted(namespace_refs) == [JURISDICTIONS_REF, POLICY_REF]

    validation_ids = [
        validation["id"]
        for source in registry["sources"]
        if source["id"] == SOURCE_ID
        for table in source["tables"]
        for validation in table.get("validations", [])
    ]
    assert validation_ids == [JURISDICTIONS_REF, POLICY_REF]

    plan = load_plan()
    assert classify_source(SOURCE_ID, source_categories(SOURCE_ID), plan.classify) == ("elections", "us-national")
