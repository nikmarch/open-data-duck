from __future__ import annotations

import json
import re
from datetime import date
from pathlib import Path

import duckdb

from odd.registry import load_registry


SOURCE_ID = "psa.building-permits"
NAMESPACE = "odd.psa_building_permits.latest"
BASE_URL = "https://openstat.psa.gov.ph/PXWeb/api/v1/en/DB/2G/CONS/BGP/"
OLD, MID, Y2025, MONTHLY = "permits_2006_2021", "permits_2022_2024", "permits_2025", "permits_2026_monthly"
YEAR_FIRST = ["Year", "Period", "Geolocation", "Type", "Item"]
AREA_FIRST = ["Geolocation", "Year", "Period", "Type", "Item"]
# table id -> (PxWeb table, order of the PxWeb dimensions, code of the whole country)
TABLES = {
    OLD: ("0012G4CBPC0.px", YEAR_FIRST, "0"),
    MID: ("0022G4GBPC1.px", YEAR_FIRST, "608"),
    Y2025: ("0032G4GBPC2.px", AREA_FIRST, "608"),
    MONTHLY: ("0042G4CBPC3.px", AREA_FIRST, "0"),
}
MEASURES = ["constructions", "floor_area_sqm", "value_thousand_php"]
POST = r"open_data_pxweb_v1_post\(\s*'([^']+)',\s*'(\{.*?\})'\s*\)"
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


def _run_offline(table_id: str, tmp_path: Path, labels: dict[str, dict[str, str]], cells: list[tuple]) -> list[dict]:
    """Run the real facade SQL on local metadata and (year, period, area, type, item, value) cells."""
    px_table, order, _ = TABLES[table_id]
    metadata = tmp_path / "metadata.json"
    # Like the API, the metadata lists Geolocation without values.
    variables = [{"code": code, "values": list(names), "valueTexts": list(names.values())} for code, names in labels.items()]
    metadata.write_text(json.dumps({"title": "t", "variables": [*variables, {"code": "Geolocation"}]}), encoding="utf-8")
    positions = [YEAR_FIRST.index(dimension) for dimension in order]
    values = ", ".join(
        "(" + ", ".join(f"'{cell[position]}'" for position in positions) + f", {'NULL' if cell[5] is None else cell[5]}::DOUBLE)"
        for cell in cells
    )
    sql = _facades()[table_id].replace(f"read_text('{BASE_URL}{px_table}')", f"read_text('{metadata}')")
    sql = re.sub(POST, lambda _: f"(VALUES {values})", sql, flags=re.S)
    assert "https://" not in sql
    result = duckdb.connect().sql(sql)
    columns = [column[0] for column in result.description]
    hints = _tables()[table_id]["columns_hint"]
    assert columns == list(hints)
    for name, column_type in zip(columns, result.types, strict=True):
        assert f"({column_type}" in hints[name]
    return [dict(zip(columns, row, strict=True)) for row in result.fetchall()]


def test_psa_building_permits_is_a_cc_by_pxweb_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["categories"] == ["property-housing"]
    assert source["geography"] == [{"level": "country", "code": "PH"}]
    assert source["license_url"] == "https://openstat.psa.gov.ph/Terms"
    assert "CC BY 4.0" in source["attribution"]
    assert all(Path(px_table).stem in source["attribution"] for px_table, _, _ in TABLES.values())
    assert [table["ref"] for table in source["tables"]] == [f"{NAMESPACE}.{name}" for name in TABLES]
    # The host answers DuckDB's HEAD probe with 404.
    assert source["discovery"]["force_download"] is True


def test_psa_building_permits_facades_read_one_whole_table_each() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]
    assert not set(re.findall(r"[a-z0-9_]+", discover_sql.lower())) & BLOCKED_TOKENS
    assert discover_sql.count(";") == 1

    names = {"Year": "year_code", "Period": "period_code", "Geolocation": "geo", "Type": "type_code", "Item": "item_code"}
    for name, sql in _facades().items():
        px_table, order, _ = TABLES[name]
        assert set(re.findall(r"https://[^']+", sql)) == {BASE_URL + px_table}
        assert [json.loads(body) for _, body in re.findall(POST, sql, re.S)] == [{"query": []}]
        # Two tables start with the year and two with the area.
        assert f"d({', '.join(names[dimension] for dimension in order)}, amount)" in sql


def test_psa_building_permits_area_names_are_complete_codes() -> None:
    for sql in _facades().values():
        [names] = re.findall(r"string_split\(replace\('((?:[^']|'')*)', chr\(10\), ''\), '\|'\)", sql)
        entries = names.replace("\n", "").replace("''", "'").split("|")
        assert len(entries) > 1800
        assert all(re.fullmatch(r"\d{10} \S.*\S", entry) for entry in entries)
        areas = {entry[:10]: entry[11:] for entry in entries}
        assert len(areas) == len(entries)
        assert areas["0000000000"] == "PHILIPPINES"
        assert areas["1381300000"] == "Quezon City"
        assert areas["1204710000"] == "M'Lang"
        assert areas["0201519000"] == "Peñablanca"
        assert not any("?" in area or area.startswith(".") or "(Capital)" in area for area in areas.values())


def test_psa_old_table_facade_aligns_codes_and_levels(tmp_path: Path) -> None:
    expected = {
        "0": ("0000000000", "PHILIPPINES", "country", None),
        "130000000": ("1300000000", "National Capital Region (NCR)", "region", None),
        "137400000": ("1374000000", "SECOND DISTRICT", "district", None),
        "133900000": ("1380600000", "City of Manila", "city or municipality", None),
        "138060100": ("1380601000", "Tondo I/II", "part of a city", None),
        "138170100": ("1381701000", "Pateros", "city or municipality", None),
        "070220000": ("0702200000", "Cebu", "province", None),
        "070222000": ("0702220000", "Cordova", "city or municipality", "Cebu"),
        "073060000": ("0730600000", "City of Cebu", "city or municipality", None),
        "990101000": ("0990101000", "City of Isabela", "city or municipality", None),
        "077777000": ("0777770000", None, "city or municipality", None),
    }
    labels = {"Year": {"0": "2021", "15": "2006"}, "Period": {"0": "Annual"}, "Type": {"0": "Total", "5": "Demolitions"}}
    cells = [("15", "0", geo, "0", item, value) for geo in expected for item, value in (("0", 7), ("1", 80), ("2", 900))]
    # The second Isabela code has empty cells in the years of the first one.
    cells += [("15", "0", "099010100", "0", item, None) for item in "012"]
    cells += [("0", "0", "0", "5", item, value) for item, value in (("0", 29), ("1", None), ("2", 25678))]
    rows = _run_offline(OLD, tmp_path, labels, cells)

    by_code = {row["area_code"]: row for row in rows if row["year"] == 2006}
    assert len(rows) == len(expected) + 1
    assert {(r["area_code"], r["area"], r["area_level"], r["province"]) for r in by_code.values()} == set(expected.values())
    assert all([row[measure] for measure in MEASURES] == [7, 80, 900] for row in by_code.values())
    [demolitions] = [row for row in rows if row["year"] == 2021]
    assert (demolitions["construction_type"], demolitions["period"]) == ("Demolitions", "Annual")
    assert [demolitions[measure] for measure in MEASURES] == [29, None, 25678]


def test_psa_later_tables_pad_codes_and_rename_the_country(tmp_path: Path) -> None:
    labels = {"Year": {"0": "2024"}, "Period": {"4": "Quarter 4"}, "Type": {"5": "Other Constructions"}}
    for name in (MID, Y2025):
        rows = _run_offline(name, tmp_path, labels, [("0", "4", geo, "5", "0", 1) for geo in ("608", "301405000")])
        assert {(row["area_code"], row["area"], row["province"]) for row in rows} == {
            ("0000000000", "PHILIPPINES", None),
            ("0301405000", "Bulacan", "Bulacan"),
        }
        assert {(row["year"], row["period"], row["construction_type"]) for row in rows} == {(2024, "Quarter 4", "Other Constructions")}


def test_psa_monthly_facade_leaves_out_areas_of_months_that_do_not_add_up(tmp_path: Path) -> None:
    labels = {"Year": {"0": "2026"}, "Period": {"0": "January", "8": "September"}, "Type": {"0": "Total", "1": "Residential"}}
    cells = [("0", month, "0", kind, "0", 1000) for month in "08" for kind in "01"]
    # January: the regions give 1,010 of 1,000. September: 90 of 1,000.
    cells += [("0", "0", "1300000000", "0", "0", 600), ("0", "0", "1400000000", "0", "0", 410)]
    cells += [("0", "8", "1300000000", "0", "0", 60), ("0", "8", "1400000000", "0", "0", 30)]
    cells += [("0", month, "1381300000", kind, "0", 5) for month in "08" for kind in "01"]
    rows = _run_offline(MONTHLY, tmp_path, labels, cells)

    january = [row for row in rows if row["month"] == date(2026, 1, 1)]
    september = [row for row in rows if row["month"] == date(2026, 9, 1)]
    assert len(january) + len(september) == len(rows)
    assert len(january) == 6
    assert sorted((row["area_level"], row["construction_type"]) for row in september) == [("country", "Residential"), ("country", "Total")]


def test_psa_building_permits_validation_pairs_select_the_same_slice() -> None:
    for name, table in _tables().items():
        px_table, order, country = TABLES[name]
        [validation] = table["validations"]
        direct_sql, odd_sql = validation["direct_sql"], validation["odd_sql"]
        assert validation["id"] == table["ref"]
        assert validation["compare"] == "exact"
        assert f"FROM {table['ref']}\n" in odd_sql

        [(url, body)] = re.findall(POST, direct_sql, re.S)
        selections = {item["code"]: item["selection"]["values"] for item in json.loads(body)["query"]}
        assert url == BASE_URL + px_table
        assert list(selections) == order
        assert selections["Geolocation"] == [country, "138130000" if name == OLD else "1381300000"]
        assert selections["Item"] == ["0", "1", "2"]
        for item, measure in enumerate(MEASURES):
            assert f"FILTER (WHERE item_code = '{item}') AS {measure}" in direct_sql
        assert validation["limit"] == 2 * len(selections["Year"]) * len(selections["Period"]) * 2
        assert direct_sql[direct_sql.index("ORDER BY") :] == odd_sql[odd_sql.index("ORDER BY") :]


def test_psa_building_permits_warns_about_its_traps() -> None:
    traps = {
        OLD: ("Cotabato City", "two codes", "four quarters do not add up"),
        MID: ("without its leading zero",),
        Y2025: ("can still revise",),
        MONTHLY: ("only the country row", "preliminary"),
    }
    common = ("Filter one area_level", "A permit is an approval", "thousand pesos", "Types differ", "Provinces change meaning", "Negros")
    for name, table in _tables().items():
        assert table["rows_estimate"] > 40_000
        warnings = "\n".join(table["warnings"])
        for trap in (*traps[name], *common):
            assert trap in warnings
        assert ("'Annual' is a row" in warnings) == (name != MONTHLY)
