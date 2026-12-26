from __future__ import annotations

import json
import re
from pathlib import Path

import duckdb

from odd.registry import load_registry


SOURCE_ID = "nbs_md.statbank"
NAMESPACE = "odd.nbs_md.latest"
BASE_URL = "https://statbank.statistica.md/PxWeb/api/v1/en/"
CPI, POPULATION = "cpi_by_major_group_monthly", "population_by_age_area_sex"
# table id -> (PxWeb table URL, PxWeb dimensions in cube order, facade code columns in the same order)
TABLES = {
    CPI: (
        BASE_URL + "40%20Statistica%20economica/05%20PRE/PRE010/serii%20lunare/PRE012400.px",
        ["Grupe majore", "Ani", "Perioade"],
        ["group_code", "year", "period_code"],
    ),
    POPULATION: (
        BASE_URL + "20%20Populatia%20si%20procesele%20demografice/POP010/POPro/POP010200rcl.px",
        ["Ani", "Varste", "Medii", "Sexe"],
        ["year", "age_code", "area_code", "sex_code"],
    ),
}


def _source() -> dict:
    registry = load_registry(Path("registry/sources.yml"))
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _tables() -> dict[str, dict]:
    return {table["id"]: table for table in _source()["tables"]}


def _facades() -> dict[str, str]:
    rows = duckdb.connect().execute(_source()["discovery"]["discover_sql"]).fetchall()
    assert [(name, reader) for name, reader, _ in rows] == [(name, "sql") for name in TABLES]
    return {name: sql for name, _, sql in rows}


def _selections(sql: str) -> dict[str, dict]:
    match = re.search(r"'(\{\"query\":.*?\})'\s*\)", sql, re.S)
    assert match is not None, sql
    return {item["code"]: item["selection"] for item in json.loads(match.group(1))["query"]}


def _run_on_cube(table_id: str, cube: str) -> list[tuple]:
    """Run the real facade SQL with an offline cube in place of the POST."""
    sql, posts = re.subn(r"open_data_pxweb_v1_post\(.*?\}'\s*\)", f"(VALUES {cube})", _facades()[table_id], flags=re.S)
    assert posts == 1
    result = duckdb.connect().execute(sql)
    assert [column[0] for column in result.description] == list(_tables()[table_id]["columns_hint"])
    return result.fetchall()


def test_nbs_md_statbank_is_a_cc_by_pxweb_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["categories"] == ["economy-labor", "demographics"]
    assert source["geography"] == [{"level": "country", "code": "MD"}]
    assert source["license_url"].startswith("https://statistica.gov.md/en/terms-of-use-of-data")
    assert "CC BY 4.0" in source["attribution"]
    assert source["release"]["latest"] == {"method": "static-pxweb-v1-post-query", "url": BASE_URL}
    assert [table["ref"] for table in source["tables"]] == [f"{NAMESPACE}.{name}" for name in TABLES]


def test_nbs_md_statbank_facades_send_one_post_for_the_whole_cube() -> None:
    for name, sql in _facades().items():
        url, dimensions, _ = TABLES[name]
        # The host answers bursts with HTTP 429, so a read must stay a single request.
        assert re.findall(r"https://[^']+", sql) == [url]
        selections = _selections(sql)
        assert list(selections) == dimensions
        assert all(selection == {"filter": "all", "values": ["*"]} for selection in selections.values())


def test_nbs_md_statbank_cpi_labels_year_to_date_periods() -> None:
    rows = _run_on_cube(CPI, "('0', '2026', '01', 104.85::DOUBLE), ('1', '2026', '09', 105.79), ('3', '2026', '12', NULL)")

    assert rows == [
        ("0", "Total", "2026", "01", "January", 104.85),
        ("1", "Food goods", "2026", "09", "January-September", 105.79),
        ("3", "Services", "2026", "12", "January-December", None),
    ]


def test_nbs_md_statbank_population_decodes_the_age_codes() -> None:
    rows = _run_on_cube(
        POPULATION,
        "('2026', '0', '0', '0', 2365645::DOUBLE), ('2026', '101', '1', '1', 10), "
        "('2026', '84', '2', '2', 20), ('2026', '102', '0', '2', 30)",
    )

    assert rows == [
        ("2026", "0", "Total", "0", "Whole country", "0", "Total", 2365645),
        ("2026", "101", "0", "1", "Urban", "1", "Male", 10),
        ("2026", "84", "84", "2", "Rural", "2", "Female", 20),
        ("2026", "102", "85 and over", "0", "Whole country", "2", "Female", 30),
    ]


def test_nbs_md_statbank_validation_pairs_select_the_same_slice() -> None:
    for name, table in _tables().items():
        url, dimensions, columns = TABLES[name]
        [validation] = table["validations"]
        direct_sql, odd_sql = validation["direct_sql"], validation["odd_sql"]

        assert validation["id"] == table["ref"]
        assert validation["compare"] == "exact"
        assert validation["order_by"] == columns
        assert f"'{url}'" in direct_sql
        assert f"FROM {table['ref']}\n" in odd_sql
        selections = _selections(direct_sql)
        for dimension, column in zip(dimensions, columns, strict=True):
            # The facade renames by position; the control names the published columns.
            assert f'"{dimension}" AS {column}' in direct_sql
            values = ", ".join(f"'{code}'" for code in selections[dimension]["values"])
            assert f"{column} IN ({values})" in odd_sql
        assert direct_sql[direct_sql.index("ORDER BY") :] == odd_sql[odd_sql.index("ORDER BY") :]


def test_nbs_md_statbank_warns_about_its_traps() -> None:
    traps = {
        CPI: ("cumulative, not single months", "PRE012600", "not a rate", "HTTP 429"),
        POPULATION: ("age_code '0' is all ages", "2024 census", "Transnistria", "preliminary", "HTTP 429"),
    }
    for name, table in _tables().items():
        warnings = "\n".join(table["warnings"])
        for trap in traps[name]:
            assert trap in warnings
