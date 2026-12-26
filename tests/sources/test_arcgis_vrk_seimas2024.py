from __future__ import annotations

import re
from pathlib import Path

import duckdb

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_FILE = Path("registry/sources/arcgis.vrk.seimas2024.yml")
SOURCE_ID = "arcgis.vrk.seimas2024"
TABLE_REF = "odd.arcgis_vrk_seimas2024.latest.precinct_list_votes"
SERVICE_URL = "https://services5.arcgis.com/1eJSoE398Vejvs53/arcgis/rest/services/LRS_2024_D_APL/FeatureServer/0"
# The layer has no PART7 and PART15 columns.
LISTS = [1, 2, 3, 4, 5, 6, 8, 9, 10, 11, 12, 13, 14, 16, 17]
PRECINCT_FIELDS = {
    "AREA1_NO": "district_no",
    "AREA1_NAME": "district_name",
    "AREA2_ID": "precinct_id",
    "AREA2_NO": "precinct_no",
    "AREA2_NAME": "precinct_name",
    "VOTERS_TOTAL": "voters_total",
    "VOTERS_TOTAL_PCT": "turnout_pct",
    "PART_WINNING_NAME": "leading_list_name",
    "PART_WINNING_ACRONYM": "leading_party",
}


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _facade_path() -> str:
    [(name, reader, path)] = duckdb.connect().execute(_source()["discovery"]["discover_sql"]).fetchall()
    assert (name, reader) == ("precinct_list_votes", "sql")
    return path


def test_vrk_records_the_publisher_terms() -> None:
    source = _source()
    text = SOURCE_FILE.read_text(encoding="utf-8")
    warnings = "\n".join(source["tables"][0]["warnings"])

    for clause in (
        "Laikotės LR teisės aktų reikalavimų;",
        "Neklaidinate vartotojų dėl informacijos šaltinių, informacijos naudojimo sąlygų, informacijos oficialumo pobūdžio;",
        "Nekeičiate duomenų tikrumo ir nesudarote kitų sąlygų, kad vartotojai būtų kitaip klaidinami;",
        "Nurodote pirminį informacijos šaltinį (Lietuvos Respublikos vyriausiąją rinkimų komisiją).",
    ):
        assert clause in text
    assert "vyriausioji rinkimų komisija (VRK)" in source["attribution"]
    assert "do not mislead users about the source" in warnings
    assert "do not alter the data's accuracy" in warnings
    assert "All values are as published." in warnings


def test_vrk_facade_unpivots_every_list_without_changing_values() -> None:
    source = _source()
    assert source["release"]["latest"]["url"] == SERVICE_URL

    # One fake precinct: list n has n * 10 votes, except list 4 with 0 votes and a NULL percentage.
    row = {field: f"'{field}'" for field in PRECINCT_FIELDS}
    for n in LISTS:
        row[f"PART{n}_ELECTIONLIST_NO"] = str(n)
        row[f"PART{n}_NAME"] = f"'List {n} '"
        row[f"PART{n}_VOTES"] = "0" if n == 4 else str(n * 10)
        row[f"PART{n}_VOTES_PCT"] = "NULL::DOUBLE" if n == 4 else f"{n}.25::DOUBLE"
    layer = "(SELECT " + ", ".join(f"{value} AS {field}" for field, value in row.items()) + ")"
    call = f"open_data_arcgis_layer('{SERVICE_URL}')"
    path = _facade_path()
    assert path.count(call) == 1

    result = duckdb.connect().execute(f"SELECT * FROM ({path.replace(call, layer)}) ORDER BY list_no")
    names = [column[0] for column in result.description]
    rows = [dict(zip(names, values)) for values in result.fetchall()]

    assert [(r["list_no"], r["list_name"], r["votes"], r["votes_pct"]) for r in rows] == [
        (n, f"List {n} ", 0 if n == 4 else n * 10, None if n == 4 else n + 0.25) for n in LISTS
    ]
    for r in rows:
        assert {field: r[column] for field, column in PRECINCT_FIELDS.items()} == {f: f for f in PRECINCT_FIELDS}


def test_vrk_validation_pair_reads_the_same_rows() -> None:
    table = _source()["tables"][0]
    [validation] = table["validations"]
    direct_sql, odd_sql = validation["direct_sql"], validation["odd_sql"]

    assert table["ref"] == validation["id"] == TABLE_REF
    assert f"read_json('{SERVICE_URL}/query?f=json&where=AREA1_NO%3D%271%27&outFields=AREA1_NO%2C" in direct_sql
    assert "returnGeometry=false" in direct_sql
    assert "open_data_" not in direct_sql
    assert f"FROM {TABLE_REF}\nWHERE district_no = '1' AND list_no IN (3, 13)\n" in odd_sql
    select = re.search(r"^SELECT .*$", odd_sql, re.MULTILINE)
    assert select is not None and select.group() in direct_sql
