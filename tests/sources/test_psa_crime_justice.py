from __future__ import annotations

import json
import re
from pathlib import Path

import duckdb

from odd.registry import load_registry


SOURCE_ID = "psa.crime-justice"
NAMESPACE = "odd.psa_crime_justice.latest"
BASE_URL = "https://openstat.psa.gov.ph/PXWeb/api/v1/en/DB/3S/C17/"
# table id -> (PxWeb table, {PxWeb dimension: code column} in the order of the cube)
TABLES = {
    "crime_by_region": ("0041H2BAMC0.px", {"Region": "region_code", "Total and Average": "measure_code", "Year": "year_code"}),
    "crime_by_type": ("0021H2BRPI0.px", {"Indicators": "indicator_code", "Type of Crime": "crime_code", "Year": "year_code"}),
    "clearance_by_region": (
        "0031H2BCPO0.px",
        {"Region": "region_code", "Peace and Order Indicator": "measure_code", "Year": "year_code"},
    ),
    "court_caseload": ("0231H2BNCI0.px", {"Court": "court_code", "Case Input": "measure_code", "Year": "year_code"}),
    "jail_population": ("0263I2BAJP0.px", {"Region": "region_code", "Jail Population Data": "measure_code", "Gender": "sex_code"}),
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


def _tables() -> dict[str, dict]:
    return {table["id"]: table for table in _source()["tables"]}


def _facades() -> dict[str, str]:
    rows = duckdb.connect().execute(_source()["discovery"]["discover_sql"]).fetchall()
    assert [(name, reader) for name, reader, _ in rows] == [(name, "sql") for name in TABLES]
    return {name: sql for name, _, sql in rows}


def _run_offline(table_id: str, tmp_path: Path, labels: list[dict[str, str]], cells: list[tuple]) -> list[dict]:
    """Run the real facade SQL on local labels (one dict per dimension) and (code, code, code, value) cells."""
    px_table, dimensions = TABLES[table_id]
    variables = [
        {"code": code, "values": list(names), "valueTexts": list(names.values())} for code, names in zip(dimensions, labels, strict=True)
    ]
    metadata = tmp_path / "metadata.json"
    metadata.write_text(json.dumps({"title": "t", "variables": variables}), encoding="utf-8")
    values = ", ".join(f"('{a}', '{b}', '{c}', {'NULL' if value is None else value}::DOUBLE)" for a, b, c, value in cells)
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


def test_psa_crime_justice_is_a_cc_by_pxweb_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["categories"] == ["crime-justice"]
    assert source["geography"] == [{"level": "country", "code": "PH"}]
    assert source["license_url"] == "https://openstat.psa.gov.ph/Terms"
    assert "CC BY 4.0" in source["attribution"]
    assert all(Path(px_table).stem in source["attribution"] for px_table, _ in TABLES.values())
    for agency in ("Philippine National Police", "Supreme Court", "Bureau of Jail Management and Penology"):
        assert agency in source["attribution"]
    assert [table["ref"] for table in source["tables"]] == [f"{NAMESPACE}.{name}" for name in TABLES]


def test_psa_crime_justice_reads_each_whole_table_without_head() -> None:
    discovery = _source()["discovery"]
    # The API answers HEAD with 404 unless the URL is in the cache.
    assert discovery["force_download"] is True
    assert not set(re.findall(r"[a-z0-9_]+", discovery["discover_sql"].lower())) & BLOCKED_TOKENS
    assert discovery["discover_sql"].count(";") == 1
    for name, sql in _facades().items():
        px_table, dimensions = TABLES[name]
        assert set(re.findall(r"https://[^']+", sql)) == {BASE_URL + px_table}
        assert re.findall(POST, sql, re.S) == [(BASE_URL + px_table, '{"query":[]}')]
        assert f"d({', '.join(dimensions.values())}, value)" in sql


def test_psa_region_facades_use_one_spelling_and_leave_out_empty_rows(tmp_path: Path) -> None:
    years = {"0": "2018", "5": "2023"}
    expected = {"0": "Philippines", "6": "IV-A CALABARZON", "10": "VII - Central Visayas"}
    spellings = {
        "crime_by_region": {"0": "Philippines", "6": "..IV-A  CALABARZON", "10": "..VII - Central Visayas"},
        "clearance_by_region": {"0": "Total", "6": "IV-A  CALABARZON", "10": "VII - Central Visayas"},
    }
    for name, regions in spellings.items():
        measures = [column for column in _tables()[name]["columns_hint"] if column not in ("region_code", "region", "year")]
        labels = [regions, {str(code): "m" for code in range(len(measures))}, years]
        # Regions have no value in the first year. Every cell has its own value.
        cells = [
            (region, code, year, None if region != "0" and year == "0" else int(region) * 100 + code * 10 + int(year))
            for region in regions
            for code in range(len(measures))
            for year in years
        ]
        rows = _run_offline(name, tmp_path, labels, cells)
        assert {(row["region_code"], row["region"], row["year"]) for row in rows} == {
            ("0", "Philippines", 2018),
            *((code, region, 2023) for code, region in expected.items()),
        }
        assert len(rows) == 4
        for row in rows:
            year = 5 if row["year"] == 2023 else 0
            assert [row[measure] for measure in measures] == [
                int(row["region_code"]) * 100 + code * 10 + year for code in range(len(measures))
            ]


def test_psa_crime_by_type_keeps_the_own_indicator_of_each_type(tmp_path: Path) -> None:
    indicators = {"0": "Total", "1": "Peace and Order Indicator", "2": "Public Safety Indicator (PSI)"}
    types = {"0": "Crime Incidents Total", "3": "Index Crimes: Murder", "17": "Non-Index Crimes: Other Non-Index Crimes:", "18": "Total PSI"}
    own = {"0": "0", "3": "1", "17": "1", "18": "2"}
    # PSA fills the pairs that do not belong together with 0 and leaves missing data empty.
    cells = [
        (indicator, crime, "0", 0 if own[crime] != indicator else None if crime == "17" else 7) for indicator in indicators for crime in types
    ]
    rows = _run_offline("crime_by_type", tmp_path, [indicators, types, {"0": "2018"}], cells)

    assert {(row["crime_code"], row["indicator"], row["crime_type"], row["incidents"]) for row in rows} == {
        ("0", "Total", "Crime Incidents Total", 7),
        ("3", "Peace and Order Indicator", "Index Crimes: Murder", 7),
        ("17", "Peace and Order Indicator", "Non-Index Crimes: Other Non-Index Crimes", None),
        ("18", "Public Safety Indicator (PSI)", "Total PSI", 7),
    }
    assert len(rows) == len(types)


def test_psa_court_and_jail_facades_put_measures_in_columns(tmp_path: Path) -> None:
    courts = {"0": "Grand Total", "3": "..Regional Trial Courts"}
    cells = [(court, code, "2", int(court) * 10 + code) for court in courts for code in range(6)]
    rows = _run_offline("court_caseload", tmp_path, [courts, {str(code): "m" for code in range(6)}, {"2": "2024"}], cells)
    assert sorted(tuple(row.values()) for row in rows) == [
        ("0", "Grand Total", 2024, 0, 1, 2, 3, 4, 5),
        ("3", "Regional Trial Courts", 2024, 30, 31, 32, 33, 34, 35),
    ]

    sexes = {"0": "Total", "1": "Male", "2": "Female"}
    cells = [("0", code, sex, None if sex != "0" and code in (0, 6, 7) else code + 1) for code in range(8) for sex in sexes]
    rows = _run_offline("jail_population", tmp_path, [{"0": "Total"}, {str(code): "m" for code in range(8)}, sexes], cells)
    assert sorted((tuple(row.values()) for row in rows), key=lambda row: row[2]) == [
        ("0", "Philippines", "Female", None, 2, 3, 4, 5, 6, None, None),
        ("0", "Philippines", "Male", None, 2, 3, 4, 5, 6, None, None),
        ("0", "Philippines", "Total", 1, 2, 3, 4, 5, 6, 7, 8),
    ]


def test_psa_crime_justice_validation_pairs_select_the_same_slice() -> None:
    for name, table in _tables().items():
        px_table, dimensions = TABLES[name]
        [validation] = table["validations"]
        direct_sql, odd_sql = validation["direct_sql"], validation["odd_sql"]
        assert validation["id"] == table["ref"]
        assert validation["compare"] == "exact"
        assert f"FROM {table['ref']}\n" in odd_sql

        [(url, body)] = re.findall(POST, direct_sql, re.S)
        selections = {item["code"]: item["selection"]["values"] for item in json.loads(body)["query"]}
        assert url == BASE_URL + px_table
        assert list(selections) == list(dimensions)
        assert f"AS d({', '.join(dimensions.values())}, value)" in direct_sql
        # Direct and facade SQL give each measure code the same column.
        measure = r"max\((?:d\.)?value\) FILTER \(WHERE (?:d\.)?measure_code = '(\d+)'\) AS (\w+)"
        assert re.findall(measure, direct_sql) == re.findall(measure, _facades()[name])
        key, other = validation["order_by"]
        key_values = next(selections[code] for code, column in dimensions.items() if column == key)
        listed = re.search(rf"\b{key} IN \(([^)]*)\)", odd_sql)
        assert listed is not None and re.findall(r"\d+", listed[1]) == key_values
        assert validation["limit"] == len(key_values) * len(selections["Gender" if other == "sex" else "Year"])
        assert direct_sql[direct_sql.index("ORDER BY") :] == odd_sql[odd_sql.index("ORDER BY") :]


def test_psa_crime_justice_warns_about_its_traps() -> None:
    traps = {
        "crime_by_region": ("swapped the populations of CAR and BARMM", "includes traffic cases", "Unreported crime"),
        "crime_by_type": ("not comparable before 2020", "Types change in 2023", "Do not sum all rows"),
        "clearance_by_region": ("2023 and 2024 only", "not a conviction", "Traffic cases are not in this table"),
        "court_caseload": ("36,000 too low", "Do not sum all rows", "not the number of new cases"),
        "jail_population": ("national prisons", "row next to 'Male' and 'Female'", "no jail capacity"),
    }
    for name, table in _tables().items():
        warnings = "\n".join(table["warnings"])
        for trap in traps[name]:
            assert trap in warnings
