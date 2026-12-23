from __future__ import annotations

import json
import re
from pathlib import Path

import duckdb

from odd.registry import load_registry
from odd.source_coverage import classify_source, load_plan, source_categories


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "fhfa.pudb"
NAMESPACE = "odd.fhfa_pudb.latest"
FHLBANK_URL = "https://www.fhfa.gov/document/d/pud/2025-pudb.csv"
ENTERPRISE_URL = "zip://https://www.fhfa.gov/document/d/pud/2025_pudb_sf_nfb.zip/2025_pudb_sf_nfb.csv"
# Published header of 2025-pudb.csv (56 columns) in file order.
FHLBANK_COLUMNS = [
    "Year", "LoanCharacteristicsID", "Bank", "FIPSStateNumericCode", "FIPSCountyCode",
    "CoreBasedStatisticalAreaCode", "CensusTractIdentifier", "CensusTractMinorityRatioPercent",
    "CensusTractMedFamIncomeAmount", "LocalAreaMedianIncomeAmount", "TotalMonthlyIncomeAmount",
    "HUDMedianIncomeAmount", "LoanAcquisitionActualUPBAmt", "LTVRatioPercent", "NoteDate",
    "LoanAcquisitionDate", "LoanPurposeType", "ProductCategoryName", "MortgageType",
    "ScheduledTotalPaymentCount", "LoanAmortizationMaxTermMonths", "MortgageLoanSellerInstType",
    "BorrowerCount", "BorrowerFirstTimeHomebuyer", "Borrower1Race1Type", "Borrower2Race1Type",
    "Borrower1SexType", "Borrower2SexType", "Borrower1AgeAtApplicationYears",
    "Borrower2AgeAtApplicationYears", "PropertyUsageType", "PropertyUnitCount", "NoteRatePercent",
    "NoteAmount", "HousingExpenseRatioPercent", "TotalDebtExpenseRatioPercent",
    "Borrower1CreditScoreValue", "Borrower2CreditScoreValue", "PMICoveragePercent",
    "EmploymentBorrowerSelfEmployed", "PropertyType", "IndexSourceType", "MarginRatePercent",
    "PrepaymentPenaltyExpirationDate", "Borrower1EthnicityType", "Borrower1Race2Type",
    "Borrower1Race3Type", "Borrower1Race4Type", "Borrower1Race5Type", "Borrower2EthnicityType",
    "Borrower2Race2Type", "Borrower2Race3Type", "Borrower2Race4Type", "Borrower2Race5Type",
    "HOEPALoanStatusType", "LienPriorityType",
]
# Published header of 2025_pudb_sf_nfb.csv (19 columns) in file order.
ENTERPRISE_COLUMNS = [
    "year_acq", "year_census", "enterprise", "record_num_sf_nfb", "metro", "tract_minority_cat",
    "tract_income_cat", "income_cat", "same_year_acq", "purpose_sf_nfb", "fed_guarantee_sf_nfb",
    "seller_type", "race_ethnicity_borr", "race_ethnicity_coborr", "sex_borr", "sex_coborr",
    "occupancy_sf_nfb", "units_num", "afford_sf",
]
PATHS = {"fhlbank_loans": FHLBANK_URL, "enterprise_sf_national_b": ENTERPRISE_URL}
COLUMNS = {"fhlbank_loans": FHLBANK_COLUMNS, "enterprise_sf_national_b": ENTERPRISE_COLUMNS}
BLOCKED_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
    "getvariable", "current_setting", "duckdb_settings", "duckdb_secrets",
}


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _tables() -> dict[str, dict]:
    return {table["id"]: table for table in _source()["tables"]}


def test_fhfa_pudb_is_a_public_domain_csv_and_zipfs_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["requirements"] == {
        "duckdb_extensions": ["httpfs", {"name": "zipfs", "repository": "community"}]
    }
    assert source["license_url"] == "https://www.fhfa.gov/about/fhfa-policies/website-privacy-policy"
    assert "neither endorsed nor certified by FHFA" in source["attribution"]
    assert "Federal Housing Finance Agency" in source["authority"]
    assert source["release"]["latest"]["source_release"] == "2025"
    assert source["discovery"]["namespace"] == NAMESPACE
    assert list(_tables()) == list(PATHS)
    for key in ("description", "homepage", "tags", "topics", "coverage", "cadence", "ai", "duckdb"):
        assert key not in source, key


def test_fhfa_pudb_discovery_is_safe_and_parses_in_plain_duckdb() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]
    tokens = set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower()))
    assert not tokens & BLOCKED_TOKENS
    assert ";" not in discover_sql.rstrip().rstrip(";")

    rows = duckdb.connect().execute(discover_sql).fetchall()
    assert [(row[0], row[1], row[2], row[3]) for row in rows] == [
        (name, "read_csv", path, None) for name, path in PATHS.items()
    ]
    assert [json.loads(row[4]) for row in rows] == [{"header": True}] * 2


def test_fhfa_pudb_tables_have_matching_validation_pairs() -> None:
    for table_id, table in _tables().items():
        ref = f"{NAMESPACE}.{table_id}"
        assert table["ref"] == ref
        assert table["rows_basis"] == "full"
        assert set(table["columns_hint"]) <= set(COLUMNS[table_id])

        (validation,) = table["validations"]
        assert validation["id"] == ref
        assert validation["release"] == "latest"
        assert validation["source_release"] == "2025"
        assert validation["compare"] == "exact"

        direct_sql = validation["direct_sql"]
        odd_sql = validation["odd_sql"]
        assert f"read_csv('{PATHS[table_id]}', header = true)" in direct_sql
        assert odd_sql.startswith("LOAD open_data_duck;\nATTACH ':memory:' AS odd (TYPE open_data_duck);\n")
        assert f"FROM {ref}\n" in odd_sql
        assert "zipfs" not in odd_sql

        def tail(sql: str) -> str:
            start = sql.index("SELECT")
            return sql[start : sql.index("FROM", start)] + sql[sql.index("WHERE") :]

        assert tail(direct_sql) == tail(odd_sql)
    enterprise_direct = _tables()["enterprise_sf_national_b"]["validations"][0]["direct_sql"]
    assert "INSTALL zipfs FROM community; LOAD zipfs;" in enterprise_direct


def test_fhfa_pudb_warnings_cover_codes_and_pinned_year() -> None:
    for table in _tables().values():
        warnings = "\n".join(table["warnings"])
        assert "2025" in warnings
        assert "neither endorsed nor certified by FHFA" in warnings
        for key in ("ask_for", "warnings"):
            assert all(isinstance(item, str) and len(item) > 10 for item in table[key]), (table["id"], key)
        assert all(isinstance(value, str) for value in table["columns_hint"].values())
    fhlbank = "\n".join(_tables()["fhlbank_loans"]["warnings"])
    assert "banded codes" in fhlbank
    assert "zero-padded VARCHAR" in fhlbank
    assert "ffiec.hmda.data-browser" in fhlbank


def test_fhfa_pudb_is_classified_as_us_property_housing() -> None:
    plan = load_plan(Path("docs/source-coverage.yml"))
    assert classify_source(SOURCE_ID, source_categories(SOURCE_ID), plan.classify) == ("property-housing", "us-national")
