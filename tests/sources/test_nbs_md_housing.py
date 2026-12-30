from __future__ import annotations

import json
import re
from pathlib import Path

import duckdb

from odd.registry import load_registry


SOURCE_ID = "nbs_md.housing"
NAMESPACE = "odd.nbs_md.latest"
BASE_URL = "https://statbank.statistica.md/PxWeb/api/v1/en/30%20Statistica%20sociala/06%20LOC/LOC010/"
STOCK, AMENITIES, OWNERSHIP = (
    "dwelling_stock_by_district",
    "dwelling_amenities_by_district",
    "dwelling_stock_by_ownership",
)
# table id -> (PxWeb table, PxWeb dimensions in cube order, facade code columns in the same order)
TABLES = {
    STOCK: (
        "LOC010100reg.px",
        ["Raioane/Regiuni", "Medii", "Ani", "Indicatori"],
        ["region_code", "area_code", "year", "indicator_code"],
    ),
    AMENITIES: (
        "LOC010300reg.px",
        ["Raioane/Regiuni", "Ani", "Medii", "Comoditati"],
        ["region_code", "year", "area_code", "amenity_code"],
    ),
    OWNERSHIP: ("LOC010080.px", ["Forme de proprietate", "Ani"], ["ownership_code", "year"]),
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


def test_nbs_md_housing_is_a_cc_by_pxweb_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["categories"] == ["property-housing"]
    assert source["geography"] == [{"level": "country", "code": "MD"}]
    assert source["license_url"].startswith("https://statistica.gov.md/en/terms-of-use-of-data")
    assert "CC BY 4.0" in source["attribution"]
    assert source["release"]["latest"] == {"method": "static-pxweb-v1-post-query", "url": BASE_URL}
    assert [table["ref"] for table in source["tables"]] == [f"{NAMESPACE}.{name}" for name in TABLES]


def test_nbs_md_housing_facades_send_one_post_for_the_whole_cube() -> None:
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


def test_nbs_md_housing_labels_areas_and_their_level() -> None:
    cubes = {STOCK: "('{}', '1', '2025', '0', 7::DOUBLE)", AMENITIES: "('{}', '2025', '1', '0', 7::DOUBLE)"}
    for name, row in cubes.items():
        codes = re.findall(r"'(\w+)' ", _tables()[name]["columns_hint"]["region_code"])
        assert len(codes) == 39
        rows = _run_on_cube(name, ", ".join(row.format(code) for code in [*codes, "999"]))

        by_code = {row[0]: row[1:3] for row in rows}
        assert by_code["0"] == ("Whole country", "country")
        assert by_code["03"] == ("Municipality Balti", "district")
        assert by_code["85"] == ("Stefan Voda", "district")
        # A code NBS adds later must stay visible, with a NULL label.
        assert by_code.pop("999")[0] is None
        assert all(region for region, _ in by_code.values())
        regions = {code for code, (_, level) in by_code.items() if level == "region"}
        assert regions == {"01", "MD011", "MD012", "MD013", "96"}
        assert sum(level == "district" for _, level in by_code.values()) == 33


def test_nbs_md_housing_labels_the_measures() -> None:
    chisinau = ("01", "Municipality Chisinau", "region")
    # The two cubes have area and year in a different order.
    assert _run_on_cube(STOCK, "('01', '0', '2025', '0', 361.4::DOUBLE), ('01', '2', '2025', '1', NULL)") == [
        (*chisinau, "0", "Urban and rural", "2025", "0", "Flats and individual houses, thousand units", 361.4),
        (*chisinau, "2", "Rural", "2025", "1", "Total area, thousand square meters", None),
    ]
    assert _run_on_cube(AMENITIES, "('01', '2025', '1', '0', 5::DOUBLE), ('01', '2025', '2', '3', 6)") == [
        (*chisinau, "2025", "1", "Urban", "0", "Water pipe", 5.0),
        (*chisinau, "2025", "2", "Rural", "3", "Gas", 6.0),
    ]
    assert _run_on_cube(OWNERSHIP, "('1', '2025', 1142.9::DOUBLE), ('3', '2025', 22.7)") == [
        ("1", "Public", "2025", 1142.9),
        ("3", "Other forms", "2025", 22.7),
    ]


def test_nbs_md_housing_validation_pairs_select_the_same_slice() -> None:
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


def test_nbs_md_housing_warns_about_its_traps() -> None:
    traps = {
        STOCK: ("Always filter indicator_code", "Break in 2016", "Second break in 2019", "Floresti 2011"),
        AMENITIES: ("floor area in thousand m2, not dwellings", "Never sum the amenities", "own well", "Break in 2016"),
        OWNERSHIP: ("floor area in thousand m2, not dwellings", "'Total' row next to its parts", "Break in 2016"),
    }
    for name, table in _tables().items():
        warnings = "\n".join(table["warnings"])
        for trap in (*traps[name], "Transnistria", "HTTP 429"):
            assert trap in warnings
