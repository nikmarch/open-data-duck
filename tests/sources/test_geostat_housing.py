from __future__ import annotations

import itertools
import json
import re
from pathlib import Path

import duckdb
import pytest

from odd.registry import load_registry


SOURCE_ID = "geostat.housing"
NAMESPACE = "odd.geostat_housing.latest"
BASE_URL = "https://pc-axis.geostat.ge/PXweb/api/v1/en/Database/"
# table id -> (PxWeb table path under BASE_URL, PxWeb variable codes in cube order)
TABLES = {
    "home_price_index": (
        "Price%20Statistics/Residential%20Property%20Price%20Index/RPPI_2020_average%3D100.px",
        ["Groups", "Year", "Quarter"],
    ),
    "construction_cost_index": (
        "Price%20Statistics/PPI/Construction%20Cost%20Index/Monthly%20CCI/Construction_Cost_2022-February%3D100.px",
        ["Groups", "Year", "Month"],
    ),
    "census_homes_by_type": (
        "Population%20Census%202014/Living%20Conditions/1-1.px",
        ["Region", "Urban/Rural", "Type of housing"],
    ),
    "census_homes_by_age": (
        "Population%20Census%202014/Living%20Conditions/2-1.px",
        ["Region", "Urban/Rural", "Individual houses/Separate apartments", "Period of dwelling construction"],
    ),
    "census_homes_by_facilities": (
        "Population%20Census%202014/Living%20Conditions/5(1).px",
        ["Region", "Urban/Rural", "Individual houses/Separate apartments", "Type of dwelling facilities"],
    ),
    "census_households_by_ownership": (
        "Population%20Census%202014/Living%20Conditions/6(2).px",
        ["Region", "Urban/Rural", "Individual houses/Separate apartments", "Type of ownership"],
    ),
}
CENSUS_TABLES = [table_id for table_id in TABLES if table_id.startswith("census_")]
# Quarters and months are published as Roman numerals; the facade turns them into integers.
ROMAN = ["I", "II", "III", "IV", "V", "VI", "VII", "VIII", "IX", "X", "XI", "XII"]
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
    assert [reader for _, reader, _ in rows] == ["sql"] * len(TABLES)
    return {name: sql for name, _, sql in rows}


def _selections(sql: str) -> dict[str, dict]:
    match = re.search(r"'(\{\"query\":.*?\})'\s*\)", sql, re.S)
    assert match is not None, sql
    return {item["code"]: item["selection"] for item in json.loads(match.group(1))["query"]}


def _labels_for(variable: str) -> list[str]:
    """Two metadata labels per dimension, chosen so the facade's label logic is exercised."""
    if variable == "Year":
        return ["2024", "2025"]
    if variable in ("Quarter", "Month"):
        return ["II", "XII" if variable == "Month" else "IV"]
    if variable == "Region":
        return ["Georgia", "C. Tbilisi"]
    if variable == "Individual houses/Separate apartments":
        # Two census tables misspell the label; the facade corrects it.
        return ["Individual houses", "Separate aprtments"]
    return [f" {variable} 0", f"{variable} 1 "]


def _expected_label(variable: str, text: str) -> int | str:
    label = text.strip()
    if variable == "Year":
        return int(label)
    if variable in ("Quarter", "Month"):
        return ROMAN.index(label) + 1
    return label.replace("aprtments", "apartments")


def test_geostat_housing_is_an_open_pxweb_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["categories"] == ["property-housing"]
    assert source["geography"] == [{"level": "country", "code": "GE"}]
    assert source["license_url"] == "https://geostat.ge/en/page/monacemta-gamoyenebis-pirobebi"
    assert "including commercial" in source["attribution"]
    assert source["discovery"]["namespace"] == NAMESPACE
    # The API answers HEAD with 404; without this the metadata GET is never sent.
    assert source["discovery"]["force_download"] is True
    assert {table["id"]: table["ref"] for table in source["tables"]} == {
        table_id: f"{NAMESPACE}.{table_id}" for table_id in TABLES
    }


def test_geostat_housing_facades_request_the_whole_cube() -> None:
    discover_sql = _source()["discovery"]["discover_sql"].rstrip().removesuffix(";")
    assert ";" not in discover_sql
    assert not set(re.findall(r"[a-z0-9_]+", discover_sql.lower())) & BLOCKED_TOKENS

    facades = _facades()
    assert list(facades) == list(TABLES)
    for table_id, sql in facades.items():
        px_table, variables = TABLES[table_id]
        # Labels (GET) and data (POST) come from the same table.
        assert re.findall(r"'(https://[^']+)'", sql) == [BASE_URL + px_table] * 2
        selections = _selections(sql)
        assert list(selections) == variables
        assert all(selection == {"filter": "all", "values": ["*"]} for selection in selections.values())
        # Only the census tables carry the footnote row that the facade drops.
        assert ("less or equal to 10" in sql) == (table_id in CENSUS_TABLES)


@pytest.mark.parametrize("table_id", list(TABLES))
def test_geostat_housing_facades_label_each_dimension_from_its_own_variable(table_id: str) -> None:
    """Run the real facade SQL with the POST and the metadata GET replaced by local tables."""
    variables = TABLES[table_id][1]
    # Two known codes per dimension, plus code '2' that the metadata does not list.
    labels = [_labels_for(variable) for variable in variables]
    con = duckdb.connect()
    con.execute(f"CREATE TABLE cube ({', '.join(f'c{i} VARCHAR' for i in range(len(variables)))}, v DOUBLE)")
    cube = [(*codes, 5.0) for codes in itertools.product("012", repeat=len(variables))]
    con.executemany(f"INSERT INTO cube VALUES ({', '.join('?' * (len(variables) + 1))})", cube)
    con.execute('CREATE TABLE metadata (variables STRUCT(code VARCHAR, "values" VARCHAR[], "valueTexts" VARCHAR[])[])')
    metadata = [
        {"code": variable, "values": ["0", "1"], "valueTexts": texts} for variable, texts in zip(variables, labels)
    ]
    con.execute("INSERT INTO metadata VALUES (?)", [metadata])

    sql, posts = re.subn(r"open_data_pxweb_v1_post\(.*?\}'\s*\)", "cube", _facades()[table_id], flags=re.S)
    sql, gets = re.subn(r"read_json\(.*?\}\)", "metadata", sql, flags=re.S)
    assert (posts, gets) == (1, 1)
    result = con.execute(sql)

    assert [column[0] for column in result.description] == list(_tables()[table_id]["columns_hint"])
    expected = set()
    for *codes, value in cube:
        row: list = []
        for variable, code, texts in zip(variables, codes, labels):
            # An unlisted code must surface as a NULL label, not as a dropped row.
            row += [code, _expected_label(variable, texts[int(code)]) if code != "2" else None]
        expected.add((*row, value))
    rows = result.fetchall()
    assert len(rows) == len(cube)
    assert set(rows) == expected


@pytest.mark.parametrize("table_id", CENSUS_TABLES)
def test_geostat_housing_census_facades_drop_the_footnote_region(table_id: str) -> None:
    """Geostat lists its '... is less or equal to 10' footnote as region '12' with no values."""
    variables = TABLES[table_id][1]
    con = duckdb.connect()
    con.execute(f"CREATE TABLE cube ({', '.join(f'c{i} VARCHAR' for i in range(len(variables)))}, v DOUBLE)")
    placeholders = ", ".join("?" * (len(variables) + 1))
    others = ["0"] * (len(variables) - 1)
    con.executemany(f"INSERT INTO cube VALUES ({placeholders})", [("0", *others, 7.0), ("12", *others, None)])
    con.execute('CREATE TABLE metadata (variables STRUCT(code VARCHAR, "values" VARCHAR[], "valueTexts" VARCHAR[])[])')
    metadata = [
        {
            "code": variable,
            "values": ["0", "12"] if variable == "Region" else ["0"],
            "valueTexts": ["Georgia", "…  is less or equal to 10"] if variable == "Region" else ["Total"],
        }
        for variable in variables
    ]
    con.execute("INSERT INTO metadata VALUES (?)", [metadata])

    sql = re.sub(r"open_data_pxweb_v1_post\(.*?\}'\s*\)", "cube", _facades()[table_id], flags=re.S)
    sql = re.sub(r"read_json\(.*?\}\)", "metadata", sql, flags=re.S)
    rows = con.execute(sql).fetchall()

    assert [(row[0], row[1], row[-1]) for row in rows] == [("0", "Georgia", 7.0)]


def test_geostat_housing_validations_compare_codes_with_labels() -> None:
    for table_id, table in _tables().items():
        px_table, variables = TABLES[table_id]
        assert set(table["key_columns"]) <= set(table["columns_hint"])
        [validation] = table["validations"]
        direct_sql, odd_sql = validation["direct_sql"], validation["odd_sql"]

        assert validation["id"] == table["ref"]
        assert validation["compare"] == "exact"
        assert f"FROM {table['ref']}\n" in odd_sql
        assert "odd." not in direct_sql
        assert f"'{BASE_URL}{px_table}'" in direct_sql
        # The control selects by code and the facade by label, so a wrong label join fails the pair.
        selections = _selections(direct_sql)
        assert list(selections) == variables
        assert all(selection["filter"] == "item" for selection in selections.values())
        assert "_code" not in odd_sql[odd_sql.index("WHERE") : odd_sql.index("ORDER BY")]
        assert direct_sql[direct_sql.index("ORDER BY") :] == odd_sql[odd_sql.index("ORDER BY") :]


def test_geostat_housing_warns_about_indexes_totals_and_suppression() -> None:
    traps = {
        "home_price_index": ("An index, not a price", "not the average of 'Flats' and 'Detached houses'", "NULL until Geostat publishes"),
        "construction_cost_index": ("mixes two breakdowns", "January 2022 is NULL"),
        "census_homes_by_type": ("Census night 2014", "10 or fewer", "footnote row"),
        "census_homes_by_age": ("Only individual houses and separate apartments", "Periods are uneven", "footnote row"),
        "census_homes_by_facilities": ("Facilities overlap", "Never sum over facility", "footnote row"),
        "census_households_by_ownership": ("Counts households, not dwellings", "interest-free loan", "footnote row"),
    }
    for table_id, table in _tables().items():
        warnings = "\n".join(table["warnings"])
        assert table["rows_estimate"] > 0
        for trap in (*traps[table_id], "Codes are positions"):
            assert trap in warnings, (table_id, trap)
