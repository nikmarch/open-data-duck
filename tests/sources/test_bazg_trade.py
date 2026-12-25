from __future__ import annotations

import datetime as dt
import re
from pathlib import Path

import duckdb
import pytest

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "bazg.trade"
NAMESPACE = "odd.bazg_trade.latest"
REPORTS = {
    "sa_country": ["SA_COUNTRY_EXP_en", "SA_COUNTRY_IMP_en"],
    "gold_imports": ["TN8_controlCode_Gold_IMP_en"],
    "sa_cpa": ["SA_CPA_EXP_en", "SA_CPA_IMP_en"],
    "country_codes": ["COUNTRY_STRUCTURE"],
}
# Same list as ValidateSourceControlledSql in src/open_data_duck_extension.cpp.
BLOCKED_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
    "getvariable", "current_setting", "duckdb_settings", "duckdb_secrets",
}
STAMP = "2026-12-10T00:00:00.000+01:00"
UPDATED = dt.date(2026, 12, 10)


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _tables() -> dict[str, dict]:
    return {table["id"]: table for table in _source()["tables"]}


def _url(report: str) -> str:
    return f"https://ocean.bazg.admin.ch/open-data-reports/{report}_v1/{report}_v1.csv"


def _paths() -> dict[str, str]:
    rows = duckdb.connect().execute(_source()["discovery"]["discover_sql"]).fetchall()
    assert {row[1] for row in rows} == {"sql"}
    return {row[0]: row[2] for row in rows}


def _read(tmp_path: Path, table_id: str, lines: list[str]) -> list[dict]:
    """Run the facade SQL on local files; each line goes to the matching report file."""
    sql = _paths()[table_id]
    header = ";".join(_tables()[table_id]["columns_hint"]).replace("update_date", "Update")
    for report, line in zip(REPORTS[table_id], lines, strict=True):
        sample = tmp_path / f"{report}.csv"
        sample.write_text(f"{header}\n{line}\n", encoding="utf-8")
        assert _url(report) in sql
        sql = sql.replace(_url(report), str(sample))
    result = duckdb.connect().execute(sql)
    names = [column[0] for column in result.description]
    assert names == list(_tables()[table_id]["columns_hint"])
    return [dict(zip(names, row, strict=True)) for row in result.fetchall()]


def test_bazg_trade_declares_four_tables() -> None:
    source = _source()
    assert source["status"] == "candidate"
    assert source["attribution"] == "Source: Federal Office for Customs and Border Security FOCBS"
    assert source["discovery"]["namespace"] == NAMESPACE
    assert [table["ref"] for table in source["tables"]] == [f"{NAMESPACE}.{name}" for name in REPORTS]


@pytest.mark.parametrize("table_id", REPORTS)
def test_every_bazg_table_carries_the_licence_conditions(table_id: str) -> None:
    """The FOCBS allows reuse on these conditions, so each table must state them."""
    warnings = "\n".join(_tables()[table_id]["warnings"])
    assert "'Source: Federal Office for Customs and Border Security FOCBS'" in warnings
    assert "must not be altered" in warnings
    assert "your own results" in warnings
    assert "state what they are based on" in warnings
    assert "provisional until the final results each June" in warnings


def test_bazg_discovery_sql_passes_the_native_sandbox() -> None:
    discover_sql = _source()["discovery"]["discover_sql"].strip()
    assert ";" not in discover_sql.removesuffix(";")
    for sql in (discover_sql, *_paths().values()):
        assert not set(re.findall(r"[a-z0-9_]+", sql.lower())) & BLOCKED_TOKENS


def test_bazg_country_reads_both_flows_and_keeps_the_calendar_day(tmp_path: Path) -> None:
    rows = _read(
        tmp_path,
        "sa_country",
        [
            f"E;403;USA;2025;3;March;10071650914;9.6E9;9.43840411E9;5.0E9;def;{STAMP}",
            f"I;321;Qatar;1995;24;1. quarter;;;;;def;{STAMP}",
        ],
    )
    assert [(row["Traffic_direction"], row["country"], row["period"]) for row in rows] == [("E", 403, 3), ("I", 321, 24)]
    assert [row["Nominal_Value"] for row in rows] == [10071650914, None]
    assert rows[0]["update_date"] == UPDATED


def test_bazg_cpa_keeps_leading_zeros(tmp_path: Path) -> None:
    numbers = ";".join(["100", "90", "111.1"] * 4)
    rows = _read(
        tmp_path,
        "sa_cpa",
        [f"{flow};01;Products of agriculture;2025;1;January;{numbers};def;{STAMP}" for flow in "EI"],
    )
    assert [row["Commodity_Group_CPA"] for row in rows] == ["01", "01"]
    assert (rows[0]["Nominal_Value"], rows[0]["Real_Value"], rows[0]["Trend_Chain_Index"]) == (100, 90, 111.1)


def test_bazg_gold_keeps_the_tariff_number_as_text(tmp_path: Path) -> None:
    (row,) = _read(
        tmp_path,
        "gold_imports",
        [
            "I;2024;1;1. quarter;1;January;7108.1200;Gold;912;at least 99.5% of gold;GB;122;United Kingdom;"
            f"470.0;2.6761265E7;2.8292009358E7;3.08530624E7;def;{STAMP}"
        ],
    )
    assert (row["Tariffnumber8"], row["Control_code"], row["Quantity_kg"]) == ("7108.1200", 912, 470.0)
    assert row["Value_CHF"] == 26761265.0


def test_bazg_country_codes_keep_open_ended_dates(tmp_path: Path) -> None:
    (row,) = _read(
        tmp_path,
        "country_codes",
        [
            '273;NA;Namibia;"";Namibie;"";Namibia;"";200000;Alle Länder;Tous les pays;Tutti i paesi;;;;;;;;;51;'
            "Alle Länder für Massnahmen;f;i;2004-01-01T00:00:00.000+01:00;2999-12-31T00:00:00.000+01:00;2026-12-10"
        ],
    )
    assert (row["countrynumber"], row["country_isoalpha2"], row["countrygroup_groupnumber"]) == (273, "NA", "200000")
    assert (row["validfrom"], row["validto"], row["update_date"]) == (dt.date(2004, 1, 1), dt.date(2999, 12, 31), UPDATED)


@pytest.mark.parametrize("table_id", REPORTS)
def test_bazg_validation_pairs_compare_the_same_rows(table_id: str) -> None:
    table = _tables()[table_id]
    (validation,) = table["validations"]
    assert validation["id"] == table["ref"]
    for report in REPORTS[table_id]:
        assert f"'{_url(report)}'" in validation["direct_sql"]
    assert f"FROM {table['ref']}\n" in validation["odd_sql"]
    assert validation["direct_sql"].split("WHERE")[1] == validation["odd_sql"].split("WHERE")[1]


def test_bazg_warns_about_misleading_reads() -> None:
    warnings = {name: "\n".join(table["warnings"]) for name, table in _tables().items()}
    for name in ("sa_country", "sa_cpa"):
        assert "Always filter period" in warnings[name]
        assert "Total 1" in warnings[name]
    assert "price index, not a volume index" in warnings["sa_cpa"]
    assert "Group by Country_isoAlpha2" in warnings["gold_imports"]
    assert "multiplies the trade values" in warnings["country_codes"]
