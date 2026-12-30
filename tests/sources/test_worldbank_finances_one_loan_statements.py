from __future__ import annotations

import re
from pathlib import Path

import duckdb
import pytest

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "worldbank.finances-one.loan-statements"
NAMESPACE = "odd.worldbank_finances.latest"
BASE = "https://financesonefiles.worldbank.org/f-one"
URLS = {
    "ibrd_loans": f"{BASE}/DS00047/RS00049/IBRD_Statement_of_Loans_and_Guarantees___Latest_Available_Snapshot.csv",
    "ida_credits": f"{BASE}/DS00001/RS00001/IDA_Statement_of_Credits__Grants_and_Guarantees___Latest_Available_Snapshot.csv",
}
BLOCKED_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
    "getvariable", "current_setting", "duckdb_settings", "duckdb_secrets",
}
# Header and one row of each file on 2026-12-30, including the UTF-8 BOM.
FIXTURES = {
    "ibrd_loans": (
        "\ufeffEnd of Period,Loan Number,Region,Country / Economy Code,Country / Economy,Borrower,"
        "Guarantor Country / Economy Code,Guarantor,Loan Type,Loan Status,Interest Rate,Currency of Commitment,"
        "Project ID,Project Name,Original Principal Amount (US$),Cancelled Amount (US$),Undisbursed Amount (US$),"
        "Disbursed Amount (US$),Repaid to IBRD (US$),Due to IBRD (US$),Exchange Adjustment (US$),"
        "Borrower's Obligation (US$),Sold 3rd Party (US$),Repaid 3rd Party (US$),Due 3rd Party (US$),"
        "Loans Held (US$),First Repayment Date,Last Repayment Date,Agreement Signing Date,Board Approval Date,"
        "Effective Date (Most Recent),Closed Date (Most Recent),Last Disbursement Date,"
        "Board approval - Fiscal year,Board approval - Calendar year\n"
        "11/30/2026,IBRD97270,SOUTH ASIA,IN,India,CONTROLLER OF AID ACCOUNTS & AUDIT,IN,India,FSL,Disbursing,0.0,,"
        "P178254,KERA,200000000.0,0.0,183071058.04,16928941.96,0.0,16928941.96,0.0,16928941.96,0.0,0.0,0.0,"
        "200000000.0,04/15/2031,04/15/2048,12/16/2024,10/31/2024,02/03/2025,11/30/2029,09/21/2026,2025,2024\n"
    ),
    "ida_credits": (
        "\ufeffEnd of Period,Credit Number,Region,Country / Economy Code,Country / Economy,Borrower,Credit Status,"
        "Service Charge Rate,Currency of Commitment,Project ID,Project Name,Original Principal Amount (US$),"
        "Cancelled Amount (US$),Undisbursed Amount (US$),Disbursed Amount (US$),Repaid to IDA (US$),"
        "Due to IDA (US$),Exchange Adjustment (US$),Borrowers Obligation (US$),Sold 3rd Party (US$),"
        "Repaid 3rd Party (US$),Due 3rd Party (US$),Credits Held (US$),First Repayment Date,Last Repayment Date,"
        "Agreement Signing Date,Board Approval Date,Effective Date (Most Recent),Closed Date (Most Recent),"
        "Last Disbursement Date,Board approval - Fiscal year,Board approval - Calendar year\n"
        "11/30/2026,IDA34880,EASTERN AND SOUTHERN AFRICA,3E,Eastern and Southern Africa,"
        "AFRICAN TRADE INSURANCE AGENCY,Repaying,0.75,XDR,P063683,Regional Trade Facilitation Project I,5000000.0,"
        "0.0,0.0,5310421.92,2859612.52,2484109.87,0.0,2484109.87,0.0,0.0,0.0,2484109.87,09/15/2011,03/15/2036,"
        "06/08/2001,04/03/2001,08/23/2001,06/30/2011,07/07/2006,2001,2001\n"
    ),
}


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _table(table_id: str) -> dict:
    return next(table for table in _source()["tables"] if table["id"] == table_id)


def test_worldbank_loan_statements_is_a_cc_by_keyless_csv_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["license_url"] == "https://financesone.worldbank.org/terms"
    for fragment in ("World Bank Group", "DS00047", "DS00001", "CC BY 4.0"):
        assert fragment in source["attribution"]
    assert source["discovery"]["namespace"] == NAMESPACE
    assert source["release"]["latest"]["url"] == URLS["ibrd_loans"]
    assert [table["ref"] for table in source["tables"]] == [f"{NAMESPACE}.{table_id}" for table_id in URLS]


def test_worldbank_loan_statements_discovery_is_safe_and_points_at_the_snapshot_files() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]

    assert not set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower())) & BLOCKED_TOKENS
    assert duckdb.connect().execute(discover_sql).fetchall() == [
        (table_id, "read_csv", url, None, '{"header":true}') for table_id, url in URLS.items()
    ]


@pytest.mark.parametrize("table_id", URLS)
def test_worldbank_loan_statements_validation_pair_reads_the_same_sample(table_id: str) -> None:
    [validation] = _table(table_id)["validations"]
    ref = f"{NAMESPACE}.{table_id}"

    assert validation["id"] == ref
    # The World Bank replaces the snapshot in place every month.
    assert validation["source_release_floats"] is True
    assert validation["compare"] == "exact"
    direct_select = validation["direct_sql"][validation["direct_sql"].index("SELECT"):]
    odd_select = validation["odd_sql"][validation["odd_sql"].index("SELECT"):]
    assert direct_select.replace(f"read_csv('{URLS[table_id]}', header = true)", ref) == odd_select


@pytest.mark.parametrize("table_id", URLS)
def test_worldbank_loan_statements_csv_fixture_matches_the_documented_columns(table_id: str, tmp_path: Path) -> None:
    fixture = tmp_path / f"{table_id}.csv"
    fixture.write_text(FIXTURES[table_id], encoding="utf-8")

    described = duckdb.connect().execute("DESCRIBE SELECT * FROM read_csv(?, header = true)", [str(fixture)]).fetchall()

    hints = _table(table_id)["columns_hint"]
    assert [row[0] for row in described] == list(hints)
    # Hints start with the type the CSV sniffer gives each column.
    assert {row[0]: row[1] for row in described} == {column: hint.split()[0] for column, hint in hints.items()}


def test_worldbank_loan_statements_metadata_covers_silent_traps() -> None:
    ibrd = "\n".join(_table("ibrd_loans")["warnings"])
    ida = "\n".join(_table("ida_credits")["warnings"])

    for warnings in (ibrd, ida):
        for fragment in ("latest floats", "DATE '1900-01-01'", "historical exchange rates", "not always ISO"):
            assert fragment in warnings
    for fragment in ("does not mean interest-free", "Guarantees are mixed with loans", "use Borrower's Obligation (US$)"):
        assert fragment in ibrd
    for fragment in ("2,711 are grants", "IDAD, IDAH, IDAE", "rounding residues"):
        assert fragment in ida
