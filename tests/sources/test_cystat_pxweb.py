from __future__ import annotations

import json
import re
from pathlib import Path

import duckdb

from odd.registry import load_registry


SOURCE_ID = "cystat.pxweb"
NAMESPACE = "odd.cystat.latest"
BASE_URL = "https://cystatdb.cystat.gov.cy/api/v1/en/8.CYSTAT-DB/"
# table id -> (PxWeb table, dimensions in cube order)
TABLES = {
    "cpi_by_coicop_monthly": ("0410070E.px", ["COICOP18", "MONTH", "INDICATOR"]),
    "gdp_expenditure_quarterly": ("0620020E.px", ["QUARTER", "MEASURE", "TYPE OF DATA", "NA AGGREGATE"]),
    "lfs_main_results_quarterly": ("0110010E.px", ["INDICATOR", "MEASURE", "SEX", "QUARTER"]),
}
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


def _run_offline(table_id: str, metadata: dict[str, dict[str, str]], cube: list[tuple]) -> list[dict]:
    """Run a facade query against fake metadata ({dimension: {code: label}}) and fake cube rows."""
    assert list(metadata) == TABLES[table_id][1]
    variables = [
        {"code": code, "values": list(labels), "valueTexts": list(labels.values())}
        for code, labels in metadata.items()
    ]
    connection = duckdb.connect()
    connection.execute(
        "CREATE TABLE fake_meta AS SELECT from_json(?::JSON, "
        """'[{"code":"VARCHAR","values":["VARCHAR"],"valueTexts":["VARCHAR"]}]') AS variables""",
        [json.dumps(variables)],
    )
    columns = ", ".join(f'"{code}" VARCHAR' for code in metadata)
    connection.execute(f'CREATE TABLE fake_cube ({columns}, "Table title" DOUBLE)')
    connection.executemany(f"INSERT INTO fake_cube VALUES ({', '.join('?' * (len(metadata) + 1))})", cube)
    sql = _discovered()[table_id][1]
    sql, metadata_reads = re.subn(r"read_json\('[^']+',\s*columns = \{[^}]*\}\)", "fake_meta", sql)
    sql, cube_reads = re.subn(r"open_data_pxweb_v1_post\(\s*'[^']+',\s*'[^']+'\s*\)", "fake_cube", sql)
    assert (metadata_reads, cube_reads) == (1, 1)
    cursor = connection.execute(sql)
    names = [column[0] for column in cursor.description]
    assert set(names) == set(next(t for t in _source()["tables"] if t["id"] == table_id)["columns_hint"])
    return [dict(zip(names, row)) for row in cursor.fetchall()]


def test_cystat_carries_the_reuse_conditions() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["categories"] == ["economy-labor"]
    assert source["geography"] == [{"level": "country", "code": "CY"}]
    assert source["license_url"] == "https://www.cystat.gov.cy/en/StaticPage?id=1491"
    # The Data Reusability notice asks for the source, a statement of changes and a disclaimer.
    assert "(c) Republic of Cyprus, Statistical Service (CYSTAT)" in source["attribution"]
    assert "Modified by Open Data Duck" in source["attribution"]
    assert "CYSTAT is not responsible" in source["attribution"]
    assert source["release"]["latest"] == {"method": "static-pxweb-v1-post-query", "url": BASE_URL}
    assert source["discovery"]["namespace"] == NAMESPACE
    assert source["discovery"]["force_download"] is True
    assert [table["id"] for table in source["tables"]] == list(TABLES)


def test_cystat_facades_read_the_whole_cube_with_labels() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]
    assert not set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower())) & BLOCKED_TOKENS
    assert discover_sql.count(";") == 1

    discovered = _discovered()
    assert list(discovered) == list(TABLES)
    for table_id, (reader, sql) in discovered.items():
        px_table, dimensions = TABLES[table_id]
        assert reader == "sql"
        # Labels must come from the table being read.
        (url,) = set(re.findall(r"https://[^']+", sql))
        assert url.startswith(BASE_URL) and url.endswith("/" + px_table)
        assert """'{"query":[]}'""" in sql
        # A code missing from the metadata must surface as a NULL label, not a dropped row.
        assert sql.count("LEFT JOIN") == len(dimensions)
        assert sorted(re.findall(r"dimension = '([^']+)'", sql)) == sorted(dimensions)


def test_cystat_cpi_labels_and_months() -> None:
    rows = _run_offline(
        "cpi_by_coicop_monthly",
        {
            "COICOP18": {"Total": "General Consumer Price Index", "CP07": "Transport"},
            "MONTH": {"0": "2018M01", "106": "2026M11"},
            "INDICATOR": {"0": "Index-Monthly", "1": "% change - same month of previous year"},
        },
        [("Total", "106", "1", 4.79), ("CP07", "0", "0", 80.0), ("CP07", "107", "0", 81.0)],
    )
    by_period = {row["period_code"]: row for row in rows}
    total = by_period["106"]
    assert (total["coicop_name"], total["period"], total["year"], total["month"]) == (
        "General Consumer Price Index", "2026M11", 2026, 11,
    )
    assert (total["indicator"], total["value"]) == ("% change - same month of previous year", 4.79)
    assert (by_period["0"]["coicop_name"], by_period["0"]["month"]) == ("Transport", 1)
    # A month missing from the metadata keeps its row.
    assert (by_period["107"]["period"], by_period["107"]["year"], by_period["107"]["value"]) == (None, None, 81.0)


def test_cystat_gdp_dimensions_are_not_swapped() -> None:
    (row,) = _run_offline(
        "gdp_expenditure_quarterly",
        {
            "QUARTER": {"0": "1995Q1", "1": "1995Q2"},
            "MEASURE": {"0": "Current prices (Million Euro)", "1": "In Real terms (Million Euro)"},
            "TYPE OF DATA": {"0": "Not seasonally adjusted (raw) data", "1": "Working day and seasonally adjusted data"},
            "NA AGGREGATE": {"0": "B1GQ Gross domestic product", "1": "P3 Total final consumption expenditure"},
        },
        [("1", "0", "1", "0", 1938.9)],
    )
    assert row == {
        "aggregate_code": "0", "aggregate": "B1GQ Gross domestic product", "esa_code": "B1GQ",
        "period_code": "1", "period": "1995Q2", "year": 1995, "quarter": 2,
        "measure_code": "0", "measure": "Current prices (Million Euro)",
        "adjustment_code": "1", "adjustment": "Working day and seasonally adjusted data",
        "value": 1938.9,
    }


def test_cystat_lfs_quarters_come_from_labels_not_positions() -> None:
    # Only the second quarter exists before 2004, so position arithmetic would be wrong.
    rows = _run_offline(
        "lfs_main_results_quarterly",
        {
            "INDICATOR": {"26": "Labour Force - 15+"},
            "MEASURE": {"0": "Number"},
            "SEX": {"0": "Total", "2": "Females"},
            "QUARTER": {"0": "1999Q2", "1": "2000Q2", "6": "2004Q3"},
        },
        [("26", "0", "0", code, 1.0) for code in ("0", "1", "6")],
    )
    assert {row["period_code"]: (row["year"], row["quarter"]) for row in rows} == {
        "0": (1999, 2), "1": (2000, 2), "6": (2004, 3),
    }
    assert {(row["indicator"], row["measure"], row["sex"]) for row in rows} == {("Labour Force - 15+", "Number", "Total")}


def test_cystat_validations_compare_codes_with_labels() -> None:
    for table in _source()["tables"]:
        ref = f"{NAMESPACE}.{table['id']}"
        assert table["ref"] == ref
        assert set(table["key_columns"]) <= set(table["columns_hint"])
        (validation,) = table["validations"]
        assert validation["id"] == ref
        assert validation["compare"] == "exact"
        direct_sql, odd_sql = validation["direct_sql"], validation["odd_sql"]
        assert f"FROM {ref}\n" in odd_sql
        assert "odd." not in direct_sql
        # The control selects by code and the facade by label, so a wrong label join fails the pair.
        assert direct_sql.count('"filter":"item"') == len(TABLES[table["id"]][1])
        assert "_code" not in odd_sql[odd_sql.index("WHERE") : odd_sql.index("ORDER BY")].replace("esa_code", "")
        assert direct_sql[direct_sql.index("ORDER BY") :] == odd_sql[odd_sql.index("ORDER BY") :]
