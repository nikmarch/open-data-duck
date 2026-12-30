from __future__ import annotations

import json
import re
from pathlib import Path

import duckdb

from odd.registry import load_registry


SOURCE_ID = "nbs_md.justice"
NAMESPACE = "odd.nbs_md.latest"
BASE_URL = "https://statbank.statistica.md/PxWeb/api/v1/en/30%20Statistica%20sociala/12%20JUS/"
CRIMES, CONVICTED, VICTIMS = (
    "recorded_crimes_by_district",
    "convicted_persons_annual",
    "domestic_violence_victims_annual",
)
# table id -> (PxWeb table, PxWeb dimensions in cube order, facade code columns in the same order)
TABLES = {
    CRIMES: (
        "JUS010/JUS010300reg.px",
        ["Raioane/Regiuni", "Tipul infractiunii", "Ani"],
        ["region_code", "crime_code", "year"],
    ),
    CONVICTED: (
        "JUS030/JUS030200rcl.px",
        ["Indicatori", "Tipul infractiunii", "Ani", "Sex"],
        ["indicator_code", "crime_code", "year", "sex_code"],
    ),
    VICTIMS: (
        "JUS010/JUS011800.px",
        ["Grupa de virsta", "Ani", "Sexe"],
        ["age_code", "year", "sex_code"],
    ),
}
# Words the native source SQL policy rejects, also inside string literals.
BLOCKED_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
}  # fmt: skip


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


def test_nbs_md_justice_is_a_cc_by_pxweb_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["categories"] == ["crime-justice"]
    assert source["geography"] == [{"level": "country", "code": "MD"}]
    assert source["license_url"].startswith("https://statistica.gov.md/en/terms-of-use-of-data")
    assert "CC BY 4.0" in source["attribution"]
    assert source["release"]["latest"] == {"method": "static-pxweb-v1-post-query", "url": BASE_URL}
    assert [table["ref"] for table in source["tables"]] == [f"{NAMESPACE}.{name}" for name in TABLES]


def test_nbs_md_justice_facades_send_one_post_for_the_whole_cube() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]
    assert not set(re.findall(r"[a-z0-9_]+", discover_sql.lower())) & BLOCKED_TOKENS
    assert discover_sql.count(";") == 1

    for name, sql in _facades().items():
        px_table, dimensions, _ = TABLES[name]
        # The host answers bursts with HTTP 429, so a read must stay a single request.
        assert re.findall(r"https://[^']+", sql) == [BASE_URL + px_table]
        selections = _selections(sql)
        assert list(selections) == dimensions
        assert all(selection == {"filter": "all", "values": ["*"]} for selection in selections.values())


def test_nbs_md_justice_labels_areas_and_their_level() -> None:
    codes = re.findall(r"'(\w+)' ", _tables()[CRIMES]["columns_hint"]["region_code"])
    assert len(codes) == 40
    rows = _run_on_cube(CRIMES, ", ".join(f"('{code}', '1', '2025', 7::DOUBLE)" for code in [*codes, "999"]))

    by_code = {row[0]: row[1:3] for row in rows}
    assert by_code["0"] == ("Whole country", "country")
    assert by_code["03"] == ("Municipality Balti", "district")
    assert by_code["85"] == ("Stefan Voda", "district")
    # A code NBS adds later must stay visible, with a NULL label.
    assert by_code.pop("999")[0] is None
    assert all(region for region, _ in by_code.values())
    regions = {code for code, (_, level) in by_code.items() if level == "region"}
    assert regions == {"01", "MD011", "MD012", "MD013", "96", "05"}
    assert sum(level == "district" for _, level in by_code.values()) == 33
    assert {row[3:] for row in rows} == {("1", "Homicide (Art.145-147 of the Penal Code)", "2025", 7.0)}


def test_nbs_md_justice_crime_codes_mean_different_things_in_the_two_tables() -> None:
    [recorded] = _run_on_cube(CRIMES, "('01', '5', '2025', 170::DOUBLE)")
    convicted = _run_on_cube(CONVICTED, "('0', '5', '2025', '1', 14::DOUBLE), ('1', '9', '2025', '2', NULL)")

    assert recorded == ("01", "Municipality Chisinau", "region", "5", "Robbery and burglary", "2025", 170.0)
    count, rate = "Convicted persons after the first instance", "Convicted persons after the first instance per 100000 population"
    assert convicted == [
        ("0", count, "5", "Robbery", "2025", "1", "Women", 14.0),
        ("1", rate, "9", "Other", "2025", "2", "Men", None),
    ]


def test_nbs_md_justice_labels_victims() -> None:
    assert _run_on_cube(VICTIMS, "('0', '2025', '0', 843::DOUBLE), ('5', '2025', '2', 28)") == [
        ("0", "Total", "2025", "0", "Both sexes", 843.0),
        ("5", "65 years and over", "2025", "2", "Men", 28.0),
    ]


def test_nbs_md_justice_validation_pairs_select_the_same_slice() -> None:
    for name, table in _tables().items():
        px_table, dimensions, columns = TABLES[name]
        [validation] = table["validations"]
        direct_sql, odd_sql = validation["direct_sql"], validation["odd_sql"]

        assert validation["id"] == table["ref"]
        assert validation["compare"] == "exact"
        assert validation["order_by"] == columns
        assert f"'{BASE_URL}{px_table}'" in direct_sql
        assert f"FROM {table['ref']}\n" in odd_sql
        selections = _selections(direct_sql)
        for dimension, column in zip(dimensions, columns, strict=True):
            # The facade renames by position; the control names the published columns.
            assert f'"{dimension}" AS {column}' in direct_sql
            values = ", ".join(f"'{code}'" for code in selections[dimension]["values"])
            assert f"{column} IN ({values})" in odd_sql
        assert direct_sql[direct_sql.index("ORDER BY") :] == odd_sql[odd_sql.index("ORDER BY") :]


def test_nbs_md_justice_warns_about_its_traps() -> None:
    traps = {
        CRIMES: ("regions do not add up to the country", "confidential", "Bender 2006 homicide 214", "Do not join"),
        CONVICTED: ("Always filter indicator_code", "11,806", "confidential", "Do not join"),
        VICTIMS: ("total row next to the parts", "known to the police"),
    }
    for name, table in _tables().items():
        warnings = "\n".join(table["warnings"])
        for trap in (*traps[name], "Transnistria", "HTTP 429"):
            assert trap in warnings
