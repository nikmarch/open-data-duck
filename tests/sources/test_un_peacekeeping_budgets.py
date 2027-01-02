from __future__ import annotations

import csv
import datetime
from pathlib import Path

import duckdb
import pytest

from odd.registry import load_registry


HDX = "https://data.humdata.org/dataset/"
BUDGET_URL = (
    HDX + "0f9e2923-847e-45f1-bfc2-5d9f75dc8f3e/resource/"
    "6d5e265d-9f03-4c6e-9d9e-4339454f6657/download/dpo-pkbudget.csv"
)
EXPENDITURE_URL = (
    HDX + "d0eab416-ed0f-41f3-8cf6-215af1da5591/resource/"
    "f25d7b83-4c8b-4e8b-8450-81903f6fa061/download/dpo-pkexp.csv"
)
REF = "odd.un_peacekeeping.latest.budget_lines"
COMMON = ["ID", "document_symbol", "mission_acronym", "start_date", "end_date", "budget_class", "budget_subclass"]
BUDGET_HEADER = [*COMMON, "appropriation", "last_update"]
EXPENDITURE_HEADER = [*COMMON, "expenditure", "last_update"]
CONTINGENTS = ["2", "A/66/590", "AMISOM", "2010-07-01", "2011-06-30", "Military and police personnel", "Military contingents"]
OBSERVERS = ["1", "A/66/590", "AMISOM", "2010-07-01", "2011-06-30", "Military and police personnel", "Military observers"]
ERP = ["1400", "A/68/731", "Support Account", "2012-07-01", "2013-06-30", "Other", "Enterprise resource planning "]


def _source() -> dict:
    registry = load_registry(Path("registry/sources.yml"))
    return next(source for source in registry["sources"] if source["id"] == "un_peacekeeping.budgets")


def _read(tmp_path: Path, budget_rows: list[list[str]], expenditure_rows: list[list[str]]) -> list[tuple]:
    """Run the facade SQL on two local CSVs and check its columns against the hints."""
    source = _source()
    con = duckdb.connect()
    ((name, reader, path),) = con.execute(source["discovery"]["discover_sql"]).fetchall()
    assert (name, reader) == ("budget_lines", "sql")
    assert BUDGET_URL in path and EXPENDITURE_URL in path
    assert "amazonaws" not in path
    budget = tmp_path / "budget.csv"
    expenditure = tmp_path / "expenditure.csv"
    with budget.open("w", newline="") as handle:
        csv.writer(handle).writerows([BUDGET_HEADER, *budget_rows])
    with expenditure.open("w", newline="") as handle:
        csv.writer(handle).writerows([EXPENDITURE_HEADER, *expenditure_rows])
    local = path.replace(BUDGET_URL, str(budget)).replace(EXPENDITURE_URL, str(expenditure))
    result = con.execute(f"SELECT * FROM ({local}) ORDER BY id")
    assert [column[0] for column in result.description] == list(source["tables"][0]["columns_hint"])
    return result.fetchall()


def test_source_is_cc_by_igo_from_the_un_data_hub() -> None:
    source = _source()
    assert source["status"] == "candidate"
    assert source["source_type"] == "ckan"
    assert source["license_url"] == "https://creativecommons.org/licenses/by/3.0/igo/legalcode"
    assert "CC BY-IGO 3.0" in source["attribution"]
    assert "https://psdata.un.org" in source["attribution"]
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert "auth" not in source
    assert source["release"]["latest"]["url"] == BUDGET_URL
    assert source["discovery"]["namespace"] == "odd.un_peacekeeping.latest"
    assert [table["ref"] for table in source["tables"]] == [REF]


def test_validation_pair_targets_the_facade() -> None:
    (table,) = _source()["tables"]
    assert table["rows_basis"] == "full"
    (validation,) = table["validations"]
    assert validation["id"] == REF
    assert validation["release"] == "latest"
    assert validation["source_release_floats"] is True
    assert validation["compare"] == "exact"
    assert validation["order_by"] == ["budget_class"]
    assert BUDGET_URL in validation["direct_sql"] and EXPENDITURE_URL in validation["direct_sql"]
    assert REF in validation["odd_sql"]


def test_budget_and_expenditure_files_join_on_id(tmp_path: Path) -> None:
    start, end = datetime.date(2010, 7, 1), datetime.date(2011, 6, 30)
    updated = datetime.date(2025, 8, 22)
    rows = _read(
        tmp_path,
        [[*OBSERVERS, "", "2025-08-22"], [*CONTINGENTS, "45594000.0", "2025-08-22"]],
        [[*CONTINGENTS, "40050400.0", "2025-08-22"], [*OBSERVERS, "", "2025-08-22"]],
    )
    assert rows == [
        (1, "A/66/590", "AMISOM", start, end, "Military and police personnel", "Military observers", None, None, updated),
        (2, "A/66/590", "AMISOM", start, end, "Military and police personnel", "Military contingents", 45594000.0, 40050400.0, updated),
    ]


def test_budget_line_without_expenditure_row_keeps_its_appropriation(tmp_path: Path) -> None:
    rows = _read(tmp_path, [[*CONTINGENTS, "45594000.0", "2025-08-22"]], [])
    assert [(row[0], row[7], row[8]) for row in rows] == [(2, 45594000.0, None)]


def test_cost_line_names_are_trimmed(tmp_path: Path) -> None:
    rows = _read(tmp_path, [[*ERP, "0.0", "2023-11-24"]], [[*ERP, "2500.0", "2023-11-24"]])
    assert [(row[5], row[6], row[7], row[8]) for row in rows] == [("Other", "Enterprise resource planning", 0.0, 2500.0)]


def test_a_non_numeric_amount_fails_instead_of_becoming_null(tmp_path: Path) -> None:
    with pytest.raises(duckdb.ConversionException):
        _read(tmp_path, [[*CONTINGENTS, "n/a", "2025-08-22"]], [])
