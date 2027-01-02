from __future__ import annotations

import re
from pathlib import Path

import duckdb

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "cso.ukraine-arrivals"
NAMESPACE = "odd.cso_ukraine_arrivals.latest"
CUBE_URL = "https://ws.cso.ie/public/api.restful/PxStat.Data.Cube_API.ReadDataset/{cube}/CSV/1.0/en"
CUBES = {
    "arrivals_by_county": "UA34",
    "arrivals_by_local_area": "UA05",
    "temporary_protection_weekly": "UA37",
    "accommodation_weekly": "UA33",
    "jobs_by_sector": "UA20",
    "jobs_by_county": "UA29",
    "welfare_weekly": "UA30",
}
# (time code column, dimension code column, dimension label column) as PxStat exports them.
LAYOUT = {
    "arrivals_by_county": ("TLIST(D1)", "Day", "C03788V04538", "County"),
    "arrivals_by_local_area": ("TLIST(D1)", "Day", "C03877V04628", "Local Electoral Area 2019"),
    "temporary_protection_weekly": ("TLIST(D1)", "Day", "C03788V04528", "Ireland"),
    "accommodation_weekly": ("TLIST(W1)", "Week", "C04040V04801", "Type of Accommodation"),
    "jobs_by_sector": ("TLIST(D1)", "Day", "C03430V04137", "NACE Sector"),
    "jobs_by_county": ("TLIST(W1)", "Week", "C03788V04538", "County"),
    "welfare_weekly": ("TLIST(W1)", "Week", "C04112V04877", "Type of Beneficiary of Social Welfare Payment"),
}
BLOCKED_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
    "getvariable", "current_setting", "duckdb_settings", "duckdb_secrets",
}  # fmt: skip


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _facades() -> dict[str, str]:
    rows = duckdb.connect().execute(_source()["discovery"]["discover_sql"]).fetchall()
    assert {reader for _, reader, _ in rows} == {"sql"}
    return {name: path for name, _, path in rows}


def _read_fixture(tmp_path: Path, table_id: str, rows: list[tuple]) -> duckdb.DuckDBPyConnection:
    """Run the facade SQL on a CSV shaped like the PxStat export: BOM, CRLF, every field quoted."""
    time_code, time_label, code, label = LAYOUT[table_id]
    header = ("STATISTIC", "Statistic Label", time_code, time_label, code, label, "UNIT", "VALUE")
    fixture = tmp_path / f"{table_id}.csv"
    text = "".join(",".join(f'"{field}"' for field in row) + "\r\n" for row in [header, *rows])
    fixture.write_bytes(text.encode("utf-8-sig"))
    connection = duckdb.connect()
    sql = _facades()[table_id].replace(CUBE_URL.format(cube=CUBES[table_id]), str(fixture))
    connection.execute(f"CREATE TABLE facade AS {sql}")
    return connection


def test_cso_ukraine_arrivals_is_a_cc_by_httpfs_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["categories"][0] == "conflict-humanitarian"
    assert source["geography"] == [{"level": "country", "code": "IE"}]
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["license_url"] == "https://www.cso.ie/en/aboutus/whoweare/copyrightpolicy/"
    assert "Central Statistics Office Ireland" in source["attribution"]
    assert "CC BY 4.0" in source["attribution"]
    for cube in CUBES.values():
        assert cube in source["attribution"]
    assert source["discovery"]["namespace"] == NAMESPACE
    assert source["release"]["latest"]["url"] == CUBE_URL.format(cube="UA34")
    assert [table["id"] for table in source["tables"]] == list(CUBES) == list(_facades())


def test_cso_ukraine_arrivals_discovery_sql_is_safe() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]

    assert ";" not in discover_sql
    assert not set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower())) & BLOCKED_TOKENS
    for table_id, sql in _facades().items():
        assert f"read_csv('{CUBE_URL.format(cube=CUBES[table_id])}'" in sql
        assert "all_varchar = true" in sql
        assert sql.count("read_csv(") == 1


def test_cso_ukraine_arrivals_validation_pairs_read_the_facade_table() -> None:
    facades = _facades()
    for table in _source()["tables"]:
        url = CUBE_URL.format(cube=CUBES[table["id"]])
        [validation] = table["validations"]
        assert table["ref"] == validation["id"] == f"{NAMESPACE}.{table['id']}"
        assert validation["release"] == "latest"
        assert validation["source_release_floats"] is True
        assert validation["compare"] == "exact"
        assert validation["limit"] >= 2
        assert url in validation["direct_sql"]
        assert url in facades[table["id"]]
        assert f"FROM {table['ref']}" in validation["odd_sql"]
        assert "read_csv" not in validation["odd_sql"]
        assert table["ask_for"]
        assert table["rows_basis"] == "full"
        assert any("Smoke sample on 2027-01-02" in warning for warning in table["warnings"])
        assert any("experimental" in warning for warning in table["warnings"])


def test_cso_ukraine_arrivals_columns_match_the_hints(tmp_path: Path) -> None:
    for table in _source()["tables"]:
        code = "10" if table["id"] in ("accommodation_weekly", "welfare_weekly") else "IE0"
        connection = _read_fixture(
            tmp_path, table["id"], [("X", "Label", "2026M12D17", "2026 December 17", code, "Ireland", "Number", "1")]
        )
        schema = {name: column_type for name, column_type, *_ in connection.execute("DESCRIBE facade").fetchall()}
        assert list(schema) == list(table["columns_hint"]), table["id"]
        assert schema["date"] == "DATE"
        for name, column_type in schema.items():
            assert column_type in table["columns_hint"][name], (table["id"], name, column_type)


def test_cso_ukraine_arrivals_pxstat_date_codes_become_dates(tmp_path: Path) -> None:
    connection = _read_fixture(
        tmp_path,
        "accommodation_weekly",
        [
            ("UA33C01", "Accommodation allocated", "2022M04D14", "2022 April 14", "30", "Serviced accommodation", "Number", "8001"),
            ("UA33C01", "Accommodation allocated", "2026M12D17", "2026 December 17", "30", "Serviced accommodation", "Number", "10141"),
        ],
    )
    rows = connection.execute("SELECT date, accommodation_code, people FROM facade ORDER BY date").fetchall()
    assert [(str(date), code, people) for date, code, people in rows] == [
        ("2022-04-14", 30, 8001),
        ("2026-12-17", 30, 10141),
    ]


def test_cso_ukraine_arrivals_statistics_become_columns_and_unpublished_is_null(tmp_path: Path) -> None:
    connection = _read_fixture(
        tmp_path,
        "arrivals_by_county",
        [
            ("UA34C01", "Number of arrivals from Ukraine", "2024M02D06", "2024 February 06", "IE0", "Ireland", "Number", "104000"),
            ("UA34C02", "With recent activity", "2024M02D06", "2024 February 06", "IE0", "Ireland", "Number", ""),
            ("UA34C01", "Number of arrivals from Ukraine", "2026M10D27", "2026 October 27", "IE0", "Ireland", "Number", "117345"),
            ("UA34C02", "With recent activity", "2026M10D27", "2026 October 27", "IE0", "Ireland", "Number", "82720"),
        ],
    )
    rows = connection.execute("SELECT date, county, arrivals, recently_active FROM facade ORDER BY date").fetchall()
    assert [(str(date), *rest) for date, *rest in rows] == [
        ("2024-02-06", "Ireland", 104000, None),
        ("2026-10-27", "Ireland", 117345, 82720),
    ]


def test_cso_ukraine_arrivals_percentages_keep_decimals_and_counts_are_whole(tmp_path: Path) -> None:
    connection = _read_fixture(
        tmp_path,
        "arrivals_by_local_area",
        [
            ("UA05C01", "Number of arrivals", "2026M10D27", "2026 October 27", "abc", "Ennistimon, Clare", "Number", "1722"),
            ("UA05C02", "Arrivals as percentage", "2026M10D27", "2026 October 27", "abc", "Ennistimon, Clare", "%", "9.53910924"),
            ("UA05C03", "Recently active", "2026M10D27", "2026 October 27", "abc", "Ennistimon, Clare", "Number", "877"),
            ("UA05C04", "Recently active as percentage", "2026M10D27", "2026 October 27", "abc", "Ennistimon, Clare", "%", "4.858187459"),
        ],
    )
    [row] = connection.execute(
        "SELECT area_code, local_electoral_area, arrivals, arrivals_pct_population, recently_active, recently_active_pct_population FROM facade"
    ).fetchall()
    assert row == ("abc", "Ennistimon, Clare", 1722, 9.53910924, 877, 4.858187459)


def test_cso_ukraine_arrivals_negative_welfare_changes_survive(tmp_path: Path) -> None:
    connection = _read_fixture(
        tmp_path,
        "welfare_weekly",
        [
            ("UA30C01", "Beneficiaries", "2026M12D17", "2026 December 17", "20", "Child benefit recipients", "Number", "14731"),
            ("UA30C02", "7 day average of change", "2026M12D17", "2026 December 17", "20", "Child benefit recipients", "Number", "0"),
            ("UA30C03", "Change over the past 7 days", "2026M12D17", "2026 December 17", "20", "Child benefit recipients", "Number", "-2"),
        ],
    )
    [row] = connection.execute(
        "SELECT payment_code, payment_type, beneficiaries, change_past_7_days, change_7_day_average FROM facade"
    ).fetchall()
    assert row == (20, "Child benefit recipients", 14731, -2, 0)


def test_cso_ukraine_arrivals_warns_about_totals_and_running_counts() -> None:
    warnings = {table["id"]: "\n".join(table["warnings"]) for table in _source()["tables"]}

    assert "not people still in Ireland" in warnings["arrivals_by_county"]
    assert "2024-09-29 and 2024-09-30" in warnings["arrivals_by_county"]
    assert "'All Local Electoral Areas'" in warnings["arrivals_by_local_area"]
    assert "running total" in warnings["temporary_protection_weekly"]
    assert "NULL is not zero" in warnings["accommodation_weekly"]
    assert "not people in work" in warnings["jobs_by_sector"]
    assert "'Unknown county'" in warnings["jobs_by_county"]
    assert "Never add the types together" in warnings["welfare_weekly"]
