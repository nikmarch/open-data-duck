from __future__ import annotations

import json
import re
from pathlib import Path

import duckdb

from odd.registry import load_registry

SOURCE_ID = "dzs.housing"
NAMESPACE = "odd.dzs_housing.latest"
BASE_URL = "https://web.dzs.hr/PXWeb/api/v1/en/"
QUARTERLY = ["Kategorije", "Indikatori", "Tromjesečje"]
BUILDINGS = ["Prostorna Jedinica", "Godina", "Vrsta zgrade", "Mjerna jedinica"]
DWELLINGS = ["Prostorne jedinice", "Godina", "Broj soba", "Mjerne jedinice"]
# table id -> (PxWeb table, its dimensions in order, the units of each POST)
TABLES = {
    "house_price_index": ("ME_PS14.px", QUARTERLY, [["*"]]),
    "house_sales_number": ("ME_PS16.px", QUARTERLY, [["*"]]),
    "house_sales_value": ("ME_PS18.px", QUARTERLY, [["*"]]),
    "building_permits": ("PX14.px", BUILDINGS, [["*"]]),
    "dwelling_permits": ("PX15.px", DWELLINGS, [["1"], ["2"]]),
    "completed_buildings": ("PX6.px", BUILDINGS, [["*"]]),
    "completed_dwellings": ("PX7.px", DWELLINGS, [["1"], ["2"]]),
    "dwelling_stock": ("PX3.px", ["Županija", "Godina", "Stambeni fond"], [["*"]]),
}
BY_AREA = ["building_permits", "dwelling_permits", "completed_buildings", "completed_dwellings"]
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


def _posts(sql: str) -> list[tuple[str, dict[str, dict]]]:
    return [
        (url, {item["code"]: item["selection"] for item in json.loads(body)["query"]})
        for url, body in re.findall(POST, sql, re.S)
    ]


def _run_offline(table_id: str, cells: list[tuple], metadata: Path | None = None) -> list[dict]:
    """Run the real facade SQL on local cells (codes, unit, value) and, for the labels, a metadata file."""
    posts = iter(TABLES[table_id][2])

    def local_cells(_: re.Match) -> str:
        units = next(posts)
        rows = [cell for cell in cells if units == ["*"] or cell[-2] in units]
        values = ", ".join(
            "(" + ", ".join(f"'{key}'" for key in cell[:-1]) + f", {'NULL' if cell[-1] is None else cell[-1]}::DOUBLE)" for cell in rows
        )
        names = ", ".join(f"c{n}" for n in range(len(rows[0])))
        return f"(SELECT * FROM (VALUES {values}) AS v({names}))"

    sql = re.sub(POST, local_cells, _facades()[table_id], flags=re.S)
    if metadata is not None:
        sql = re.sub(r"read_json\('[^']+'", lambda _: f"read_json('{metadata}'", sql)
    assert "https://" not in sql
    result = duckdb.connect().sql(sql)
    hints = _tables()[table_id]["columns_hint"]
    assert result.columns == list(hints)
    for name, column_type in zip(result.columns, result.types, strict=True):
        assert f"({column_type}" in hints[name]
    return [dict(zip(result.columns, row, strict=True)) for row in result.fetchall()]


def _metadata(tmp_path: Path, labels: dict[str, dict[str, str]]) -> Path:
    path = tmp_path / "metadata.json"
    variables = [
        {"code": code, "text": code, "values": list(names), "valueTexts": list(names.values())} for code, names in labels.items()
    ]
    path.write_text(json.dumps({"title": "t", "variables": variables}), encoding="utf-8")
    return path


def test_dzs_housing_is_an_attribution_only_pxweb_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["categories"] == ["property-housing"]
    assert source["geography"] == [{"level": "country", "code": "HR"}]
    assert source["license_url"] == "https://web.dzs.hr/Hrv/about_us/Legals/Open%20Licence.pdf"
    assert "Open Licence of the Republic of Croatia" in source["attribution"]
    assert all(re.search(rf"\b{Path(px).stem}\b", source["attribution"]) for px, _, _ in TABLES.values())
    assert source["discovery"]["namespace"] == NAMESPACE
    assert [table["ref"] for table in source["tables"]] == [f"{NAMESPACE}.{name}" for name in TABLES]


def test_dzs_housing_facades_select_every_dimension_of_one_table() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]
    assert not set(re.findall(r"[a-z0-9_]+", discover_sql.lower())) & BLOCKED_TOKENS
    assert discover_sql.count(";") == 1

    for name, sql in _facades().items():
        px_table, dimensions, units = TABLES[name]
        [url] = set(re.findall(r"https://[^']+", sql))
        assert url.startswith(BASE_URL) and url.endswith(f"/{px_table}")
        posts = _posts(sql)
        # The dwelling tables are over the cap of 100,000 cells, so they are read one unit at a time.
        assert [selections[dimensions[-1]]["values"] for _, selections in posts] == units
        for _, selections in posts:
            assert list(selections) == dimensions
            assert all(selections[code] == {"filter": "all", "values": ["*"]} for code in dimensions[:-1])


def test_dzs_quarterly_facades_put_indicators_in_columns() -> None:
    cells = [("1", "1", "2026Q2", 0.8), ("1", "2", "2026Q2", 9.2), ("1", "3", "2026Q2", 107.13)]
    cells += [("0", "1", "2002Q1", None), ("0", "2", "2002Q1", None), ("0", "3", "2002Q1", 30.5)]
    for name in ("house_price_index", "house_sales_number", "house_sales_value"):
        rows = _run_offline(name, cells)
        assert sorted(tuple(row.values()) for row in rows) == [
            ("Newly built dwellings", "2026Q2", 107.13, 0.8, 9.2),
            ("Total", "2002Q1", 30.5, None, None),
        ]


def test_dzs_house_price_index_names_every_category() -> None:
    rows = _run_offline("house_price_index", [(code, "3", "2026Q2", 100) for code in "012345"])
    names = {"Total", "Newly built dwellings", "Existing dwellings", "City of Zagreb", "Adriatic coast", "Other"}
    assert {row["category"] for row in rows} == names


def test_dzs_area_facades_name_areas_and_drop_headings(tmp_path: Path) -> None:
    areas = {
        "00000000": "REPUBLIC OF CROATIA",
        "01000000": "County of Zagreb",
        "01100000": " TOWNS:",
        "01101015": "Dugo Selo",
        "01200000": " MUNICIPALITIES:",
        "01205509": "Bedenica",
        "10000000": "County of Virovitica-Podravina",
        "20000000": "County of Međimurje",
    }
    expected = {
        ("00000000", "REPUBLIC OF CROATIA", "country", None),
        ("01000000", "County of Zagreb", "county", "County of Zagreb"),
        ("01101015", "Dugo Selo", "town", "County of Zagreb"),
        ("01205509", "Bedenica", "municipality", "County of Zagreb"),
        ("10000000", "County of Virovitica-Podravina", "county", "County of Virovitica-Podravina"),
        ("20000000", "County of Međimurje", "county", "County of Međimurje"),
    }
    for name in BY_AREA:
        area, year, kind, unit = TABLES[name][1]
        # The code of 2025 is an empty string in PX14.
        labels = {area: areas, year: {"24": "2024", "": "2025"}, kind: {"1": "Total"}, unit: {"1": "Number", "2": "m2"}}
        values = {"1": 7, "2": 800, "3": None}
        cells = [(code, y, "1", u, value) for code in areas for y in ("24", "") for u, value in values.items()]
        rows = _run_offline(name, cells, _metadata(tmp_path, labels))

        assert len(rows) == 2 * len(expected)
        assert {(r["area_code"], r["area"], r["area_level"], r["county"]) for r in rows} == expected
        assert {r["year"] for r in rows} == {2024, 2025}
        measures = (7, 800, None) if "building" in name else (7, 800)
        assert {tuple(r.values())[5:] for r in rows} == {("Total", *measures)}


def test_dzs_dwelling_stock_facade(tmp_path: Path) -> None:
    labels = {"Županija": {"00000000": "REPUBLIC OF CROATIA", "18000000": "County of Istra"}, "Godina": {"25": "2025"}}
    cells = [(code, "25", unit, value) for code in labels["Županija"] for unit, value in (("1", 9), ("2", 70))]
    rows = _run_offline("dwelling_stock", cells, _metadata(tmp_path, labels))
    assert sorted(tuple(row.values()) for row in rows) == [
        ("00000000", "REPUBLIC OF CROATIA", "country", 2025, 9, 70),
        ("18000000", "County of Istra", "county", 2025, 9, 70),
    ]


def test_dzs_housing_validation_pairs_select_the_same_slice() -> None:
    facades = _facades()
    for name, table in _tables().items():
        [validation] = table["validations"]
        direct_sql, odd_sql = validation["direct_sql"], validation["odd_sql"]
        assert validation["id"] == table["ref"]
        assert validation["compare"] == "exact"
        assert f"FROM {table['ref']}\n" in odd_sql

        [(url, selections)] = _posts(direct_sql)
        assert url == _posts(facades[name])[0][0]
        assert list(selections) == TABLES[name][1]
        # One dimension becomes the measure columns; the others give the rows.
        pivot = "Indikatori" if TABLES[name][1] == QUARTERLY else TABLES[name][1][-1]
        rows = 1
        for code, selection in selections.items():
            rows *= 1 if code == pivot else len(selection["values"])
        assert validation["limit"] == rows
        assert direct_sql[direct_sql.index("ORDER BY") :] == odd_sql[odd_sql.index("ORDER BY") :]


def test_dzs_housing_warns_about_its_traps() -> None:
    tables = _tables()
    warnings = {name: "\n".join(table["warnings"]) for name, table in tables.items()}
    for name, text in warnings.items():
        assert tables[name]["rows_estimate"] > 0
        assert "HTTP 429" in text
    for name in BY_AREA:
        for trap in ("Filter one area_level", "in the table twice", "NULL is DZS's '-'", "belong to two places"):
            assert trap in warnings[name]
    for name in ("building_permits", "dwelling_permits"):
        assert "A permit is an approval" in warnings[name]
    assert "not a price" in warnings["house_price_index"]
    assert "does not hold the number of sales" in warnings["house_sales_number"]
    assert "thousand m2" in warnings["dwelling_stock"]
