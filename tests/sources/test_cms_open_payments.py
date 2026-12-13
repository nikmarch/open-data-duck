from __future__ import annotations

import json
import re
from pathlib import Path

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "cms.open-payments"
NAMESPACE = "odd.cms_open_payments.py2025"
TABLE_REF = f"{NAMESPACE}.state_nature_of_payment_summary"
CSV_URL = (
    "https://download.cms.gov/openpayments/SMRY_RPTS_P06302026_06032026/"
    "PBLCTN_NTR_OF_PYMT_BY_STATE_SMRY_PGYR2025_P06302026_06032026.csv"
)
SELECTED_COLUMNS = (
    "State_Code, State_Name, Nature_of_Payment, Recipient_Type, Program_Year, "
    "Total_Number_of_Physicians, Total_Payment_Amount_Physician, Total_Payment_Count_Physician"
)
BLOCKED_SOURCE_SQL_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
}


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def test_open_payments_is_a_public_domain_program_year_csv_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["license_url"] == "https://www.usa.gov/government-works"
    assert "Open Payments" in source["authority"]
    assert "do not imply CMS endorsement" in source["attribution"]
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["release"]["latest"]["url"] == CSV_URL
    assert source["discovery"]["namespace"] == NAMESPACE
    assert [table["id"] for table in source["tables"]] == ["state_nature_of_payment_summary"]


def test_open_payments_validation_pair_matches_issue() -> None:
    table = _source()["tables"][0]
    validation = table["validations"][0]

    assert table["ref"] == TABLE_REF
    assert validation["id"] == TABLE_REF
    assert validation["release"] == "py2025"
    assert validation["compare"] == "exact"
    assert validation["order_by"] == ["Nature_of_Payment"]
    assert validation["limit"] == 5
    assert f"read_csv('{CSV_URL}', header = true)" in validation["direct_sql"]
    assert f"FROM {TABLE_REF}" in validation["odd_sql"]
    assert "read_csv" not in validation["odd_sql"]
    for sql in (validation["direct_sql"], validation["odd_sql"]):
        assert SELECTED_COLUMNS in sql
        assert (
            "WHERE State_Code = 'AK' AND Recipient_Type = 'Covered Recipient Physician' "
            "AND Total_Payment_Count_Physician > 0"
        ) in sql
        assert "ORDER BY Nature_of_Payment" in sql
        assert "LIMIT 5" in sql


def test_open_payments_discovery_is_a_plain_pinned_csv_reader() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]

    assert "'read_csv' AS reader" in discover_sql
    assert f"'{CSV_URL}' AS path" in discover_sql
    assert discover_sql.count(";") == 1
    start = discover_sql.index("'{") + 1
    end = discover_sql.index("}'", start) + 1
    assert json.loads(discover_sql[start:end]) == {"header": True}

    # The native source-SQL validator tokenizes on non-alphanumerics, ignoring string literals.
    tokens = set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower()))
    assert not tokens & BLOCKED_SOURCE_SQL_TOKENS


def test_open_payments_metadata_warns_about_recipient_type_and_publication_drift() -> None:
    table = _source()["tables"][0]
    hints = table["columns_hint"]

    for column in [
        "Country_Code", "State_Code", "Nature_of_Payment", "Recipient_Type", "Program_Year",
        "Total_Number_of_Physicians", "Total_Payment_Amount_Physician", "Total_Payment_Count_Physician",
    ]:
        assert column in hints

    warnings = "\n".join(table["warnings"])
    assert "zero, not NULL" in warnings
    assert "Country_Code = 'US'" in warnings
    assert "general payments only" in warnings
    assert "P06302026" in warnings
    assert "403" in warnings
    assert any("recipient type" in item for item in table["ask_for"])
