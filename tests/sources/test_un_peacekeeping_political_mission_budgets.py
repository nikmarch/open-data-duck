from __future__ import annotations

import csv
import datetime
from pathlib import Path

import duckdb
import pytest

from odd.registry import load_registry


SOURCE_ID = "un_peacekeeping.political-mission-budgets"
BUDGET_URL = (
    "https://data.humdata.org/dataset/7f4125be-7c01-4ef7-8f1b-69f1a9f59627/resource/"
    "63af850a-0dc7-43f9-bf3c-38c526f33a36/download/dppa-spmbudget.csv"
)
SPENDING_URL = (
    "https://data.humdata.org/dataset/3ba0fabb-0f8c-4af4-95be-c7bc7b4f3d58/resource/"
    "cd89b81e-9a9c-4e89-8bd5-9a5a28309d56/download/dppa-spmexp.csv"
)
COMMON = ["id", "doc_symbol", "agenda_item", "thematic_cluster", "mission"]
TAIL = ["year", "last_update"]
# Real upstream rows: the Afghanistan mission under its 2020 spelling with a
# leading space, and under its 2026 acronym.
UNAMA_2020 = [
    "47", "A/75/6 (Sect. 3)/Add.1", "Proposed programme budget for 2021", "UNAMA and UNAMI",
    " United Nations Assistance Mission in Afghanistan (UNAMA)", "134790.2", "2020", "2023-10-31",
]
UNAMA_2026 = [
    "306", "A/81/6 (Sect. 3)/Add.1", "Proposed programme budget for 2027", "UNAMA and UNAMI",
    "UNAMA", "105776.1", "2026", "2026-08-07",
]
UNAMA_SPENT_2025 = [
    "321", "A/81/6 (Sect. 3)/Add.1", "Proposed programme budget for 2027", "UNAMA and UNAMI",
    "UNAMA", "111238.6", "2025", "2026-08-07",
]


def _source() -> dict:
    registry = load_registry(Path("registry/sources.yml"))
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _table(source: dict, table_id: str) -> dict:
    return next(table for table in source["tables"] if table["id"] == table_id)


def _facades() -> dict[str, str]:
    con = duckdb.connect()
    rows = con.execute(_source()["discovery"]["discover_sql"]).fetchall()
    assert [(name, reader) for name, reader, _ in rows] == [
        ("political_mission_budget", "sql"),
        ("political_mission_spending", "sql"),
    ]
    return {name: path for name, _, path in rows}


def _read(tmp_path: Path, table_id: str, url: str, amount: str, *rows: list[str]) -> list[tuple]:
    """Run one facade on a local CSV with the upstream header and check its columns."""
    path = _facades()[table_id]
    assert url in path
    sample = tmp_path / f"{table_id}.csv"
    with sample.open("w", newline="") as handle:
        csv.writer(handle).writerows([[*COMMON, amount, *TAIL], *rows])
    con = duckdb.connect()
    result = con.execute(f"SELECT * FROM ({path.replace(url, str(sample))}) ORDER BY id")
    assert [column[0] for column in result.description] == list(_table(_source(), table_id)["columns_hint"])
    return result.fetchall()


def test_source_is_cc_by_igo_from_the_un_data_hub() -> None:
    source = _source()
    assert source["source_type"] == "ckan"
    assert source["license_url"] == "https://creativecommons.org/licenses/by/3.0/igo/legalcode"
    assert "CC BY-IGO 3.0" in source["attribution"]
    assert "dppa-spmbudget" in source["attribution"] and "dppa-spmexp" in source["attribution"]
    assert source["release"]["latest"]["url"] == BUDGET_URL
    assert [table["ref"] for table in source["tables"]] == [
        "odd.un_peacekeeping.latest.political_mission_budget",
        "odd.un_peacekeeping.latest.political_mission_spending",
    ]


def test_each_table_reads_its_own_hdx_resource() -> None:
    facades = _facades()
    assert BUDGET_URL in facades["political_mission_budget"]
    assert SPENDING_URL not in facades["political_mission_budget"]
    assert SPENDING_URL in facades["political_mission_spending"]
    assert BUDGET_URL not in facades["political_mission_spending"]


def test_budget_trims_missions_and_types_amount_year_and_date(tmp_path: Path) -> None:
    rows = _read(tmp_path, "political_mission_budget", BUDGET_URL, "appropriation", UNAMA_2026, UNAMA_2020)
    assert rows == [
        (
            47, "A/75/6 (Sect. 3)/Add.1", "Proposed programme budget for 2021", "UNAMA and UNAMI",
            "United Nations Assistance Mission in Afghanistan (UNAMA)", 134790.2, 2020, datetime.date(2023, 10, 31),
        ),
        (
            306, "A/81/6 (Sect. 3)/Add.1", "Proposed programme budget for 2027", "UNAMA and UNAMI",
            "UNAMA", 105776.1, 2026, datetime.date(2026, 8, 7),
        ),
    ]


def test_spending_has_the_same_shape_with_an_expenditure_column(tmp_path: Path) -> None:
    rows = _read(tmp_path, "political_mission_spending", SPENDING_URL, "expenditure", UNAMA_SPENT_2025)
    assert rows == [
        (
            321, "A/81/6 (Sect. 3)/Add.1", "Proposed programme budget for 2027", "UNAMA and UNAMI",
            "UNAMA", 111238.6, 2025, datetime.date(2026, 8, 7),
        ),
    ]
    budget = list(_table(_source(), "political_mission_budget")["columns_hint"])
    spending = list(_table(_source(), "political_mission_spending")["columns_hint"])
    assert [column for column in budget if column != "appropriation"] == [
        column for column in spending if column != "expenditure"
    ]


def test_a_non_numeric_amount_fails_instead_of_becoming_null(tmp_path: Path) -> None:
    broken = [*UNAMA_2026[:5], "n/a", *UNAMA_2026[6:]]
    with pytest.raises(duckdb.ConversionException):
        _read(tmp_path, "political_mission_budget", BUDGET_URL, "appropriation", broken)


def test_validations_order_by_amount_then_mission() -> None:
    source = _source()
    for table_id, amount in (("political_mission_budget", "appropriation"), ("political_mission_spending", "expenditure")):
        (validation,) = _table(source, table_id)["validations"]
        assert validation["compare"] == "exact"
        assert validation["order_by"] == [f"{amount} DESC", "mission"]
        assert validation["limit"] == 5
        assert "trim(mission) AS mission" in validation["direct_sql"]
        assert f"odd.un_peacekeeping.latest.{table_id}" in validation["odd_sql"]
