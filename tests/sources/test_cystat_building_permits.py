from __future__ import annotations

import json
import re
from pathlib import Path

import duckdb

from odd.registry import load_registry


SOURCE_ID = "cystat.building-permits"
NAMESPACE = "odd.cystat_building_permits.latest"
BASE_URL = "https://cystatdb.cystat.gov.cy/api/v1/en/8.CYSTAT-DB/Construction/Building%20Permits/"
MEASURES = "NUMBER/AREA/VALUE/DWELLING UNITS"
VALUE_COLUMNS = ["permits", "area_m2", "value_eur_thousand", "dwelling_units"]
# table id -> (PxWeb table, dimensions in cube order, key columns)
TABLES = {
    "permits_by_type_monthly": (
        "1440005E",
        ["MONTH", "TYPE OF PROJECT", "MEASUREMENT", "REFERENCE PERIOD"],
        ["period", "project_type"],
    ),
    "permits_by_type_annual": ("1440006E", ["YEAR", "TYPE OF PROJECT", "MEASUREMENT"], ["year", "project_type"]),
    "permits_by_district_monthly": (
        "1440010E",
        ["MONTH", "DISTRICT", "URBAN/RURAL", "MEASUREMENT", "REFERENCE PERIOD"],
        ["period", "district", "area_type"],
    ),
    "permits_by_district_annual": (
        "1440011E",
        ["YEAR", "DISTRICT", "URBAN/RURAL", "MEASUREMENT"],
        ["year", "district", "area_type"],
    ),
}
# These mix different numbers in one column, so every request must fix them.
FIXED = {"MEASUREMENT", "REFERENCE PERIOD"}
BLOCKED_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
    "getvariable", "current_setting", "duckdb_settings", "duckdb_secrets",
}


def _source() -> dict:
    registry = load_registry(Path("registry/sources.yml"))
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _discovered() -> dict[str, tuple[str, str]]:
    rows = duckdb.connect().execute(_source()["discovery"]["discover_sql"]).fetchall()
    return {name: (reader, sql) for name, reader, sql in rows}


def _post_query(sql: str) -> dict[str, dict]:
    [body] = re.findall(r"'(\{\"query\":.*\})'", sql)
    return {item["code"]: item["selection"] for item in json.loads(body)["query"]}


def _run_offline(table_id: str, metadata: dict[str, dict[str, str]], cube: list[tuple]) -> list[dict]:
    """Run a facade query against fake metadata ({dimension: {code: label}}) and fake cube rows."""
    dimensions = TABLES[table_id][1]
    variables = [
        {"code": code, "values": list(labels), "valueTexts": list(labels.values())} for code, labels in metadata.items()
    ]
    connection = duckdb.connect()
    connection.execute(
        "CREATE TABLE fake_meta AS SELECT from_json(?::JSON, "
        """'[{"code":"VARCHAR","values":["VARCHAR"],"valueTexts":["VARCHAR"]}]') AS variables""",
        [json.dumps(variables)],
    )
    columns = [f'"{code}" VARCHAR' for code in dimensions] + [f'"{i}" DOUBLE' for i in range(4)]
    connection.execute(f"CREATE TABLE fake_cube ({', '.join(columns)})")
    connection.executemany(f"INSERT INTO fake_cube VALUES ({', '.join('?' * len(columns))})", cube)
    sql = _discovered()[table_id][1]
    sql, metadata_reads = re.subn(r"read_json\('[^']+',\s*columns = \{[^}]*\}\)", "fake_meta", sql)
    sql, cube_reads = re.subn(r"open_data_pxweb_v1_post\(\s*'[^']+',\s*'[^']+'\s*\)", "fake_cube", sql)
    assert (metadata_reads, cube_reads) == (1, 1)
    cursor = connection.execute(sql)
    names = [column[0] for column in cursor.description]
    assert names == list(next(t for t in _source()["tables"] if t["id"] == table_id)["columns_hint"])
    return [dict(zip(names, row)) for row in cursor.fetchall()]


def test_cystat_building_permits_carries_the_reuse_conditions() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["categories"] == ["property-housing"]
    assert source["geography"] == [{"level": "country", "code": "CY"}]
    assert source["license_url"] == "https://www.cystat.gov.cy/en/StaticPage?id=1491"
    # The Data Reusability notice asks for the source, a statement of changes and a disclaimer.
    assert "(c) Republic of Cyprus, Statistical Service (CYSTAT)" in source["attribution"]
    assert "Modified by Open Data Duck" in source["attribution"]
    assert "CYSTAT is not responsible" in source["attribution"]
    assert all(px_table in source["attribution"] for px_table, *_ in TABLES.values())
    assert source["release"]["latest"] == {"method": "static-pxweb-v1-post-query", "url": BASE_URL}
    assert source["discovery"]["namespace"] == NAMESPACE
    assert source["discovery"]["force_download"] is True
    assert [table["id"] for table in source["tables"]] == list(TABLES)


def test_cystat_building_permits_facades_request_numbers_for_single_periods() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]
    assert not set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower())) & BLOCKED_TOKENS
    assert discover_sql.count(";") == 1

    discovered = _discovered()
    assert list(discovered) == list(TABLES)
    for table_id, (reader, sql) in discovered.items():
        px_table, dimensions, _ = TABLES[table_id]
        assert reader == "sql"
        # Labels must come from the table being read.
        assert set(re.findall(r"https://[^']+", sql)) == {f"{BASE_URL}{px_table}.px"}
        # PxWeb drops a dimension that the query leaves out, which would shift the columns.
        query = _post_query(sql)
        assert list(query) == [*dimensions, MEASURES]
        for code, selection in query.items():
            expected = {"filter": "item", "values": ["0"]} if code in FIXED else {"filter": "all", "values": ["*"]}
            assert selection == expected, (table_id, code)
        # A code missing from the metadata must surface as a NULL label, not a dropped row.
        labelled = [code for code in dimensions if code not in FIXED]
        assert sql.count("LEFT JOIN") == sql.count("JOIN") == len(labelled)
        assert re.findall(r"dimension = '([^']+)'", sql) == labelled


def test_cystat_building_permits_monthly_labels_and_measures() -> None:
    rows = _run_offline(
        "permits_by_type_monthly",
        {
            "MONTH": {"0": "2003M01", "284": "2026M09"},
            "TYPE OF PROJECT": {"1": "Single houses", "23": "TOTAL"},
        },
        [
            ("284", "23", "0", "0", 742.0, 318166.0, 379505.0, 1718.0),
            ("0", "1", "0", "0", 367.0, 80899.0, 54033.0, 325.0),
            ("285", "23", "0", "0", 1.0, 2.0, 3.0, None),
        ],
    )
    assert rows[0] == {
        "period": "2026M09", "year": 2026, "month": 9, "project_type": "TOTAL",
        "permits": 742.0, "area_m2": 318166.0, "value_eur_thousand": 379505.0, "dwelling_units": 1718.0,
    }
    assert (rows[1]["period"], rows[1]["month"], rows[1]["project_type"]) == ("2003M01", 1, "Single houses")
    # A month missing from the metadata keeps its row.
    assert (rows[2]["period"], rows[2]["year"], rows[2]["permits"]) == (None, None, 1.0)


def test_cystat_building_permits_district_and_area_are_not_swapped() -> None:
    metadata = {
        "DISTRICT": {"0": "Lefkosia", "1": "Ammochostos"},
        "URBAN/RURAL": {"0": "Total", "1": "Urban"},
    }
    values = dict(zip(VALUE_COLUMNS, (3170.0, 1101292.0, 1309628.0, 5374.0)))
    (annual,) = _run_offline(
        "permits_by_district_annual", {"YEAR": {"22": "2025"}, **metadata}, [("22", "0", "1", "0", *values.values())]
    )
    assert annual == {"year": 2025, "district": "Lefkosia", "area_type": "Urban", **values}
    (monthly,) = _run_offline(
        "permits_by_district_monthly",
        {"MONTH": {"275": "2025M12"}, **metadata},
        [("275", "1", "0", "0", "0", *values.values())],
    )
    assert monthly == {
        "period": "2025M12", "year": 2025, "month": 12, "district": "Ammochostos", "area_type": "Total", **values,
    }


def test_cystat_building_permits_validations_compare_codes_with_labels() -> None:
    for table in _source()["tables"]:
        _, dimensions, keys = TABLES[table["id"]]
        ref = f"{NAMESPACE}.{table['id']}"
        assert table["ref"] == ref
        assert table["rows_estimate"] > 0
        assert table["key_columns"] == [*keys, *VALUE_COLUMNS]
        assert set(table["key_columns"]) <= set(table["columns_hint"])
        (validation,) = table["validations"]
        assert validation["id"] == ref
        assert validation["compare"] == "exact"
        assert validation["order_by"] == keys
        direct_sql, odd_sql = validation["direct_sql"], validation["odd_sql"]
        assert f"FROM {ref}\n" in odd_sql
        assert "odd." not in direct_sql
        # The control maps codes to labels by hand, so a wrong label join in the facade fails the pair.
        assert "read_json" not in direct_sql
        query = _post_query(direct_sql)
        assert list(query) == [*dimensions, MEASURES]
        assert all(query[code]["filter"] == "item" for code in dimensions)
        assert all(query[code]["values"] == ["0"] for code in FIXED & set(dimensions))
        for code in dimensions:
            if code not in FIXED:
                assert all(f"WHEN '{value}' THEN" in direct_sql for value in query[code]["values"])
        assert direct_sql[direct_sql.index("ORDER BY") :] == odd_sql[odd_sql.index("ORDER BY") :]


def test_cystat_building_permits_warnings_cover_the_pitfalls() -> None:
    for table in _source()["tables"]:
        warnings = "\n".join(table["warnings"])
        assert "Break in 2024" in warnings
        assert "A permit is a plan" in warnings
        assert "10 calls per 10 seconds" in warnings
        if "_type_" in table["id"]:
            assert "Do not add all rows" in warnings
            assert "more than 900 m2" in warnings
            assert "includes road construction in 2003-2006" in warnings
        else:
            assert "Filter both columns before you add up" in warnings
            assert "Ammochostos has no urban area" in warnings
