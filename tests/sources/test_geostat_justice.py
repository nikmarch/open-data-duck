from __future__ import annotations

import itertools
import json
import re
from pathlib import Path

import duckdb
import pytest

from odd.registry import load_registry


SOURCE_ID = "geostat.justice"
NAMESPACE = "odd.geostat_justice.latest"
BASE_URL = "https://pc-axis.geostat.ge/PXWeb/api/v1/en/Database/Social%20Statistics/Justice/"
# table id -> (PxWeb table, PxWeb variable codes in cube order)
TABLES = {
    "recorded_crimes": ("Number_of_Recorded_Crimes.px", ["types of crime", "years"]),
    "convicts_by_crime": ("Number_of_Conv.px", ["types of crime", "years"]),
    "convicts_by_penalty": ("Number_of_convicts_penalties.px", ["type of penalties", "years"]),
    "prison_population": ("Prison_population.px", ["Age", "Year", "Gender"]),
    "domestic_violence": ("Data_on_dv_by_age.px", ["Region", "Age", "Year", "Perpetrator, Victim", "Gender"]),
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
    assert [reader for _, reader, _ in rows] == ["sql"] * len(TABLES)
    return {name: sql for name, _, sql in rows}


def _selections(sql: str) -> dict[str, dict]:
    match = re.search(r"'(\{\"query\":.*?\})'\s*\)", sql, re.S)
    assert match is not None, sql
    return {item["code"]: item["selection"] for item in json.loads(match.group(1))["query"]}


def test_geostat_justice_is_an_open_pxweb_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["categories"] == ["crime-justice"]
    assert source["geography"] == [{"level": "country", "code": "GE"}]
    assert source["license_url"] == "https://geostat.ge/en/page/monacemta-gamoyenebis-pirobebi"
    assert "including commercial" in source["attribution"]
    assert source["discovery"]["namespace"] == NAMESPACE
    # The API answers HEAD with 404; without this the metadata GET is never sent.
    assert source["discovery"]["force_download"] is True
    assert {table["id"]: table["ref"] for table in source["tables"]} == {
        table_id: f"{NAMESPACE}.{table_id}" for table_id in TABLES
    }


def test_geostat_justice_facades_request_the_whole_cube() -> None:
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


@pytest.mark.parametrize("table_id", list(TABLES))
def test_geostat_justice_facades_label_each_dimension_from_its_own_variable(table_id: str) -> None:
    """Run the real facade SQL with the POST and the metadata GET replaced by local tables."""
    variables = TABLES[table_id][1]
    # Two known codes per dimension, plus code '2' that the metadata does not list.
    labels = [
        ["2024", "2025"] if variable.lower() in ("year", "years") else [f" {variable} 0", f"{variable} 1 "]
        for variable in variables
    ]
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
        for code, texts in zip(codes, labels):
            # An unlisted code must surface as a NULL label, not as a dropped row.
            label = texts[int(code)].strip() if code != "2" else None
            row += [code, int(label) if label and label.isdigit() else label]
        expected.add((*row, value))
    rows = result.fetchall()
    assert len(rows) == len(cube)
    assert set(rows) == expected


def test_geostat_justice_validations_compare_codes_with_labels() -> None:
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


def test_geostat_justice_warns_about_totals_breaks_and_labels() -> None:
    traps = {
        "recorded_crimes": ("jumps between 2017 and 2018", "Do not join the two tables"),
        "convicts_by_crime": ("'Larceny' is a loose translation", "Do not join the two tables"),
        "convicts_by_penalty": ("execution of the verdict was deferred",),
        "prison_population": ("no row for both sexes", "NULL means none"),
        "domestic_violence": ("Always filter role", "Abkhazia AR is NULL"),
    }
    for table_id, table in _tables().items():
        warnings = "\n".join(table["warnings"])
        assert table["rows_estimate"] > 0
        for trap in (*traps[table_id], "Codes are positions"):
            assert trap in warnings
