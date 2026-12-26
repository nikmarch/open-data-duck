from __future__ import annotations

import json
import re
from pathlib import Path

import duckdb
import pytest

from odd.registry import load_registry


SOURCE_ID = "geostat.pxweb"
NAMESPACE = "odd.geostat.latest"
BASE_URL = "https://pc-axis.geostat.ge/PXWeb/api/v1/en/Database/"
# table id -> (PxWeb table, dimensions)
TABLES = {
    "cpi_yoy_by_region_group_monthly": (
        "CPI_in_Georgia%28same_month_of_the_previous_year%3D100_orenovani2.px",
        ["Region", "Groups", "Year", "month"],
    ),
    "gdp_by_activity_quarterly": ("03_GDP_at_current_prices.px", ["Activity", "Period"]),
    "population_by_age_sex": ("02-1-population-by-age-and-sex.px", ["age", "year", "sex"]),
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


def _run_offline(sql: str, metadata: dict[str, list[str]], value_column: str) -> list[dict]:
    """Run a facade query against fake metadata and a fake cube holding every code combination."""
    variables = [
        {"code": code, "values": [str(i) for i in range(len(labels))], "valueTexts": labels}
        for code, labels in metadata.items()
    ]
    connection = duckdb.connect()
    connection.execute(
        "CREATE TABLE fake_meta AS SELECT from_json(?::JSON, "
        """'[{"code":"VARCHAR","values":["VARCHAR"],"valueTexts":["VARCHAR"]}]') AS variables""",
        [json.dumps(variables)],
    )
    dimensions = " CROSS JOIN ".join(
        f'(SELECT unnest(range({len(labels)}))::VARCHAR AS "{code}")' for code, labels in metadata.items()
    )
    connection.execute(f'CREATE TABLE fake_cube AS SELECT *, 1.0::DOUBLE AS "{value_column}" FROM {dimensions}')
    sql = re.sub(r"read_json\('[^']+'\)", "fake_meta", sql)
    sql = re.sub(r"open_data_pxweb_v1_post\('[^']+', '[^']+'\)", "fake_cube", sql)
    cursor = connection.execute(sql)
    names = [column[0] for column in cursor.description]
    return [dict(zip(names, row)) for row in cursor.fetchall()]


def test_geostat_is_an_open_pxweb_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["categories"] == ["economy-labor", "demographics"]
    assert source["geography"] == [{"level": "country", "code": "GE"}]
    assert source["license_url"] == "https://geostat.ge/en/page/monacemta-gamoyenebis-pirobebi"
    assert "including commercial" in source["attribution"]
    assert source["release"]["latest"] == {"method": "static-pxweb-v1-post-query", "url": BASE_URL}
    assert source["discovery"]["namespace"] == NAMESPACE
    # The API answers HEAD with 404; without this the metadata GET is never sent.
    assert source["discovery"]["force_download"] is True
    assert [table["id"] for table in source["tables"]] == list(TABLES)


def test_geostat_facades_read_the_whole_cube_with_labels() -> None:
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
        body = json.loads(re.search(r"', '(\{.*?\})'\) AS d", sql).group(1))
        assert body == {
            "query": [{"code": code, "selection": {"filter": "all", "values": ["*"]}} for code in dimensions]
        }
        # A code missing from the metadata must surface as a NULL label, not a dropped row.
        assert sql.count("LEFT JOIN") == len(dimensions)


def test_geostat_cpi_months_are_numbers() -> None:
    roman = ["I", "II", "III", "IV", "V", "VI", "VII", "VIII", "IX", "X", "XI", "XII"]
    rows = _run_offline(
        _discovered()["cpi_yoy_by_region_group_monthly"][1],
        {"Region": ["Georgia"], "Groups": ["Total"], "Year": ["2004"], "month": roman},
        "Consumer Price Indices (Same month of the previous year=100)",
    )
    assert {row["month_code"]: row["month"] for row in rows} == {str(i): i + 1 for i in range(12)}
    assert {row["year"] for row in rows} == {2004}


@pytest.mark.parametrize(
    ("label", "year", "quarter", "preliminary"),
    [
        ("I 10", 2010, 1, False),
        ("IV  23", 2023, 4, False),
        ("2010", 2010, None, False),
        ("III 26*", 2026, 3, True),
        ("2026*", 2026, None, True),
    ],
)
def test_geostat_gdp_period_labels_are_parsed(label: str, year: int, quarter: int | None, preliminary: bool) -> None:
    activities = {
        "(=) GDP at market prices": "million GEL",
        "GDP per capita in GEL": "GEL",
        "GDP per capita, USD": "USD",
        "GDP in mil. USD": "million USD",
        "Exchange rate, USD/GEL, average of the same period": "GEL per USD",
    }
    rows = _run_offline(
        _discovered()["gdp_by_activity_quarterly"][1],
        {"Activity": list(activities), "Period": [label]},
        "Gross Domestic Product by  Activity and Period",
    )
    assert {row["activity"]: row["unit"] for row in rows} == activities
    assert {(row["year"], row["quarter"], row["is_preliminary"]) for row in rows} == {(year, quarter, preliminary)}


def test_geostat_population_age_is_not_the_code() -> None:
    rows = _run_offline(
        _discovered()["population_by_age_sex"][1],
        {"age": ["Total", "0", "1", "85 +"], "year": ["2015"], "sex": ["Both Sexes"]},
        "Population as of 1 January by age and sex (single years of age)",
    )
    assert {row["age"]: row["age_from"] for row in rows} == {"Total": None, "0": 0, "1": 1, "85 +": 85}


def test_geostat_validations_compare_codes_with_labels() -> None:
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
        assert '"filter":"item"' in direct_sql and '"filter":"all"' not in direct_sql
        assert "_code" not in odd_sql[odd_sql.index("WHERE") : odd_sql.index("ORDER BY")]
        assert direct_sql[direct_sql.index("ORDER BY") :] == odd_sql[odd_sql.index("ORDER BY") :]
