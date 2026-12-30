from __future__ import annotations

import json
import re
from pathlib import Path

import duckdb

from odd.registry import load_registry


SOURCE_ID = "psa.housing-census"
NAMESPACE = "odd.psa_housing_census.latest"
BASE_URL = "https://openstat.psa.gov.ph/PXWeb/api/v1/en/DB/1A/PO_2020/"
GEO = "Geographic Location"
BUILDING = "Type of Building"
# table id -> (PxWeb table, {PxWeb dimension: code column} in the order of the cube, value column)
TABLES = {
    "households_by_tenure": (
        "0071A6DTSH0.px",
        {"Tenure Status of the Housing Unit/Lot": "tenure_code", GEO: "geo_code", BUILDING: "building_code"},
        "households",
    ),
    "units_by_building_type": (
        "0041A6DTOB0.px",
        {BUILDING: "building_code", GEO: "geo_code", "Parameter": "measure_code"},
        "value",
    ),
    "units_by_floors": (
        "0051A6DBNF0.px",
        {BUILDING: "building_code", GEO: "geo_code", "Number of Floors": "floors_code"},
        "occupied_units",
    ),
    "units_by_floor_area": (
        "0061A6DFAO0.px",
        {"Number of Occupants": "occupants_code", GEO: "geo_code", "Floor Area of the Housing Unit": "floor_area_code"},
        "occupied_units",
    ),
}
POST = r"open_data_pxweb_v1_post\(\s*'([^']+)',\s*'(\{.*?\})'\s*\)"
# Words the native source SQL policy rejects, also inside string literals.
BLOCKED_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
}  # fmt: skip


def _source() -> dict:
    registry = load_registry(Path("registry/sources.yml"))
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _facades() -> dict[str, str]:
    rows = duckdb.connect().execute(_source()["discovery"]["discover_sql"]).fetchall()
    assert [(name, reader) for name, reader, _ in rows] == [(name, "sql") for name in TABLES]
    return {name: sql for name, _, sql in rows}


def test_psa_housing_census_is_a_cc_by_pxweb_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["categories"] == ["property-housing"]
    assert source["geography"] == [{"level": "country", "code": "PH"}]
    assert source["license_url"] == "https://openstat.psa.gov.ph/Terms"
    assert "CC BY 4.0" in source["attribution"]
    assert all(Path(px_table).stem in source["attribution"] for px_table, _, _ in TABLES.values())
    assert [table["ref"] for table in source["tables"]] == [f"{NAMESPACE}.{name}" for name in TABLES]


def test_psa_housing_census_reads_each_whole_cube_without_head() -> None:
    discovery = _source()["discovery"]
    # The API answers HEAD with 404 unless the URL is in the cache.
    assert discovery["force_download"] is True
    assert not set(re.findall(r"[a-z0-9_]+", discovery["discover_sql"].lower())) & BLOCKED_TOKENS
    assert discovery["discover_sql"].count(";") == 1
    for name, sql in _facades().items():
        url = BASE_URL + TABLES[name][0]
        assert set(re.findall(r"https://[^']+", sql)) == {url}
        assert re.findall(POST, sql, re.S) == [(url, '{"query":[]}')]


def test_psa_housing_census_facades_add_labels_levels_and_regions(tmp_path: Path) -> None:
    # Real labels, with the codes out of text order ('10' sorts before '2').
    areas = {
        "0": ("PHILIPPINES /a", "PHILIPPINES", "country", None),
        "2": ("..REGION VII (CENTRAL VISAYAS)", "REGION VII (CENTRAL VISAYAS)", "region", "REGION VII (CENTRAL VISAYAS)"),
        "3": ("....Cebu *", "Cebu", "province or city", "REGION VII (CENTRAL VISAYAS)"),
        "4": (
            "....City of Lapu-Lapu (Opon)",
            "City of Lapu-Lapu (Opon)",
            "province or city",
            "REGION VII (CENTRAL VISAYAS)",
        ),
        "9": ("..BANGSAMORO (", "BANGSAMORO (BARMM)", "region", "BANGSAMORO (BARMM)"),
        "10": ("....Eight (8) Area Clusters ***", "Eight (8) Area Clusters", "province or city", "BANGSAMORO (BARMM)"),
        "11": ("..CARAGA (BARMM)", "CARAGA (BARMM)", "region", "CARAGA (BARMM)"),
    }
    hints = {table["id"]: table["columns_hint"] for table in _source()["tables"]}
    for name, sql in _facades().items():
        px_table, dimensions, value = TABLES[name]
        variables = [
            {"code": code, "values": list(areas), "valueTexts": [area[0] for area in areas.values()]}
            if code == GEO
            else {"code": code, "values": ["1"], "valueTexts": [f"{code} label /a" if code == "Parameter" else f"{code} label"]}
            for code in dimensions
        ]
        metadata = tmp_path / f"{name}.json"
        metadata.write_text(json.dumps({"title": "t", "variables": variables}), encoding="utf-8")
        rows = ", ".join(
            "(" + ", ".join(f"'{geo if code == GEO else 1}'" for code in dimensions) + f", {position}::DOUBLE)"
            for position, geo in enumerate([*areas, "999"])
        )
        sql = sql.replace(f"read_text('{BASE_URL}{px_table}')", f"read_text('{metadata}')")
        sql = re.sub(POST, lambda _: f"(VALUES {rows})", sql, flags=re.S)
        assert "https://" not in sql

        result = duckdb.connect().sql(sql)
        columns = [column[0] for column in result.description]
        assert columns == list(hints[name])
        for column, column_type in zip(columns, result.types, strict=True):
            assert f"({column_type}" in hints[name][column]
        by_area = {row["geo_code"]: row for row in (dict(zip(columns, row, strict=True)) for row in result.fetchall())}
        assert len(by_area) == len(areas) + 1
        for position, (geo, (_, area, level, region)) in enumerate(areas.items()):
            row = by_area[geo]
            assert (row["area"], row["area_level"], row["region"], row[value]) == (area, level, region, position)
            for code, column in dimensions.items():
                if code != GEO:
                    # Each code '1' gets the label of its own dimension.
                    assert row[columns[columns.index(column) + 1]] == f"{code} label"
        # A code that is missing in the metadata stays visible, with NULL labels.
        assert by_area["999"]["area"] is None


def test_psa_housing_census_validation_pairs_select_the_same_slice() -> None:
    for table in _source()["tables"]:
        px_table, dimensions, value = TABLES[table["id"]]
        [validation] = table["validations"]
        direct_sql, odd_sql = validation["direct_sql"], validation["odd_sql"]
        assert validation["id"] == table["ref"]
        assert validation["compare"] == "exact"
        assert f"FROM {table['ref']}\n" in odd_sql

        [(url, body)] = re.findall(POST, direct_sql, re.S)
        assert url == BASE_URL + px_table
        columns = ", ".join([*dimensions.values(), value])
        # The direct query names the columns by position, in the order of the cube.
        assert f"AS d({columns})" in direct_sql
        assert f"SELECT {columns}\n" in direct_sql and f"SELECT {columns}\n" in odd_sql
        query = {item["code"]: item["selection"]["values"] for item in json.loads(body)["query"]}
        assert list(query) == list(dimensions)
        rows = 1
        for code, values in query.items():
            listed = re.search(rf"\b{dimensions[code]} IN \(([^)]*)\)", odd_sql)
            assert listed is not None
            assert re.findall(r"\d+", listed[1]) == values
            rows *= len(values)
        assert validation["limit"] == rows
        assert sorted(validation["order_by"]) == sorted(dimensions.values())
        assert direct_sql[direct_sql.index("ORDER BY") :] == odd_sql[odd_sql.index("ORDER BY") :]


def test_psa_housing_census_warns_about_its_traps() -> None:
    traps = {
        "households_by_tenure": ("own the house but not the lot", "about half", "This table counts households"),
        "units_by_building_type": ("Always filter one measure_code", "not the total population"),
        "units_by_floors": ("housing units, not buildings", "total at code '0'"),
        "units_by_floor_area": ("'10' sorts before '2'", "total at code '0'"),
    }
    for table in _source()["tables"]:
        assert table["rows_estimate"] > 0
        warnings = "\n".join(table["warnings"])
        for trap in (*traps[table["id"]], "Filter to one level", "exclude their highly urbanized cities", "no vacancy rate"):
            assert trap in warnings
