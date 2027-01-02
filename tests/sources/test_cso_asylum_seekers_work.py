from __future__ import annotations

import re
from pathlib import Path

import duckdb

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "cso.asylum-seekers-work"
NAMESPACE = "odd.cso_asylum_seekers_work.latest"
CUBE_URL = "https://ws.cso.ie/public/api.restful/PxStat.Data.Cube_API.ReadDataset/{cube}/CSV/1.0/en"
CUBES = {
    "applicants_by_nationality": "IAIP02",
    "work_by_arrival_year": "IAIP03",
    "jobs_by_sector": "DEIIPA01",
    "weekly_pay_by_sector": "DEIIPA03",
    "weekly_pay_by_country": "DEIIPA07",
}
# Upstream CSV headers on 2027-01-02, between "Statistic Label" and "UNIT".
HEADERS = {
    "applicants_by_nationality": ("TLIST(A1)", "Year Daily Expense Allowance Activity Started", "C04149V04916", "Country of Nationality"),
    "work_by_arrival_year": (
        "TLIST(A1)", "Year Daily Expense Allowance Activity Started", "C02199V02655", "Sex", "C01936V02368", "Year of Activity",
    ),
    "jobs_by_sector": ("TLIST(A1)", "Year", "C02598V03152", "Economic Sector"),
    "weekly_pay_by_sector": (
        "TLIST(A1)", "Year", "C02598V03152", "Economic Sector", "C04577V05362", "Daily Expense Allowance Status", "C02199V02655", "Sex",
    ),
    "weekly_pay_by_country": ("TLIST(A1)", "Year", "C04068V04830", "Country", "C04577V05362", "Daily Expense Allowance Status"),
}
BLOCKED_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
    "getvariable", "current_setting", "duckdb_settings", "duckdb_secrets",
}


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _facades() -> dict[str, str]:
    rows = duckdb.connect().execute(_source()["discovery"]["discover_sql"]).fetchall()
    assert {reader for _, reader, _ in rows} == {"sql"}
    return {name: path for name, _, path in rows}


def _read_fixture(tmp_path: Path, table_id: str, rows: list[tuple]) -> duckdb.DuckDBPyConnection:
    # Like the PxStat export: a byte order mark, CRLF rows, every field quoted.
    header = ("STATISTIC", "Statistic Label", *HEADERS[table_id], "UNIT", "VALUE")
    assert all(len(row) == len(header) for row in rows)
    fixture = tmp_path / f"{table_id}.csv"
    text = "".join(",".join(f'"{field}"' for field in row) + "\r\n" for row in [header, *rows])
    fixture.write_bytes(text.encode("utf-8-sig"))
    connection = duckdb.connect()
    sql = _facades()[table_id].replace(CUBE_URL.format(cube=CUBES[table_id]), str(fixture))
    connection.execute(f"CREATE TABLE facade AS {sql}")
    return connection


def test_cso_asylum_seekers_work_is_a_cc_by_httpfs_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["categories"] == ["conflict-humanitarian", "economy-labor"]
    assert source["geography"] == [{"level": "country", "code": "IE"}]
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["license_url"] == "https://www.cso.ie/en/aboutus/whoweare/copyrightpolicy/"
    assert "CC BY 4.0" in source["attribution"]
    assert source["discovery"]["namespace"] == NAMESPACE
    assert [table["id"] for table in source["tables"]] == list(CUBES) == list(_facades())
    for table in source["tables"]:
        assert table["rows_estimate"] > 0
        assert re.fullmatch(r"\d{4}-\d{2}-\d{2}", table["rows_as_of"])


def test_cso_asylum_seekers_work_discovery_sql_is_safe() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]

    assert ";" not in discover_sql
    assert not set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower())) & BLOCKED_TOKENS


def test_cso_asylum_seekers_work_validation_pairs_read_the_facade_table() -> None:
    facades = _facades()
    for table in _source()["tables"]:
        url = CUBE_URL.format(cube=CUBES[table["id"]])
        [validation] = table["validations"]
        assert table["ref"] == validation["id"] == f"{NAMESPACE}.{table['id']}"
        assert url in validation["direct_sql"]
        assert url in facades[table["id"]]
        assert f"FROM {table['ref']}" in validation["odd_sql"]
        assert "read_csv" not in validation["odd_sql"]
        assert validation["compare"] == "exact"


def test_cso_asylum_seekers_work_columns_match_the_hints(tmp_path: Path) -> None:
    year_columns = {
        "applicants_by_nationality": ("year",),
        "work_by_arrival_year": ("start_year", "activity_year"),
        "jobs_by_sector": ("year",),
        "weekly_pay_by_sector": ("year",),
        "weekly_pay_by_country": ("year",),
    }
    for table in _source()["tables"]:
        filler = ["2024" if name.startswith(("TLIST", "Year", "C01936")) else "X" for name in HEADERS[table["id"]]]
        connection = _read_fixture(tmp_path, table["id"], [("X", "Label", *filler, "Number", "1")])
        schema = {name: column_type for name, column_type, *_ in connection.execute("DESCRIBE facade").fetchall()}
        assert list(schema) == list(table["columns_hint"]), table["id"]
        for column in year_columns[table["id"]]:
            assert schema[column] == "INTEGER"
        value_column = "persons" if table["id"] == "applicants_by_nationality" else "value"
        assert schema[value_column] == ("BIGINT" if value_column == "persons" else "DOUBLE")


def test_cso_asylum_seekers_work_nationality_level_separates_total_countries_and_groups(tmp_path: Path) -> None:
    connection = _read_fixture(
        tmp_path,
        "applicants_by_nationality",
        [
            ("IAIP02C01", "International protection persons", "2024", "2024", "-", "All citizenships", "Number", "17250"),
            ("IAIP02C01", "International protection persons", "2024", "2024", "NG", "Nigeria", "Number", "4176"),
            ("IAIP02C01", "International protection persons", "2024", "2024", "AFR3", "Africa(3)", "Number", "300"),
            ("IAIP02C01", "International protection persons", "2024", "2024", "OTHC6", "Other Countries(6)", "Number", "40"),
            ("IAIP02C01", "International protection persons", "2016", "2016", "BW", "Botswana", "Number", ""),
        ],
    )
    assert connection.execute(
        "SELECT nationality_level, nationality_code, persons FROM facade ORDER BY nationality_level, nationality_code"
    ).fetchall() == [
        ("all", "-", 17250),
        ("country", "BW", None),
        ("country", "NG", 4176),
        ("group", "AFR3", 300),
        ("group", "OTHC6", 40),
    ]


def test_cso_asylum_seekers_work_years_before_arrival_are_null_not_zero(tmp_path: Path) -> None:
    label = "Employment activity of international protection persons"
    connection = _read_fixture(
        tmp_path,
        "work_by_arrival_year",
        [
            ("IAIP03C04", label, "2022", "2022", "-", "Both sexes", "2021", "2021", "%", ""),
            ("IAIP03C04", label, "2022", "2022", "-", "Both sexes", "2022", "2022", "%", "28.8"),
            ("IAIP03C04", label, "2022", "2022", "-", "Both sexes", "2023", "2023", "%", "77.3"),
        ],
    )
    assert connection.execute(
        "SELECT start_year, activity_year, sex_code, value FROM facade ORDER BY activity_year"
    ).fetchall() == [(2022, 2021, "-", None), (2022, 2022, "-", 28.8), (2022, 2023, "-", 77.3)]


def test_cso_asylum_seekers_work_pay_groups_keep_codes_and_labels(tmp_path: Path) -> None:
    label = "Median Weekly Earnings of International Protection Applicants"
    connection = _read_fixture(
        tmp_path,
        "weekly_pay_by_sector",
        [
            ("DEIIPA03C02", label, "2024", "2024", "-", "All NACE economic sectors", "10", "International Protection Applicant's Group", "-", "Both sexes", "Euro", "544.09"),
            ("DEIIPA03C02", label, "2024", "2024", "-", "All NACE economic sectors", "20", "General Employment Population", "-", "Both sexes", "Euro", "711.56"),
        ],
    )
    assert connection.execute(
        "SELECT pay_group_code, pay_group, sector_code, statistic_code, value FROM facade ORDER BY pay_group_code"
    ).fetchall() == [
        ("10", "International Protection Applicant's Group", "-", "DEIIPA03C02", 544.09),
        ("20", "General Employment Population", "-", "DEIIPA03C02", 711.56),
    ]


def test_cso_asylum_seekers_work_country_pay_keeps_null_cells(tmp_path: Path) -> None:
    label = "Median Weekly Earnings of International Protection Applicants"
    connection = _read_fixture(
        tmp_path,
        "weekly_pay_by_country",
        [
            ("DEIIPA07C02", label, "2024", "2024", "GE", "Georgia", "10", "International Protection Applicant's Group", "Euro", "658.6"),
            ("DEIIPA07C02", label, "2024", "2024", "SY", "Syrian Arab Republic (the)", "10", "International Protection Applicant's Group", "Euro", ""),
        ],
    )
    assert connection.execute("SELECT country_code, pay_group_code, value FROM facade ORDER BY country_code").fetchall() == [
        ("GE", "10", 658.6),
        ("SY", "10", None),
    ]


def test_cso_asylum_seekers_work_warns_about_overlapping_rows_and_shared_value_column() -> None:
    tables = {table["id"]: "\n".join(table["warnings"]) for table in _source()["tables"]}

    assert "nationality_level" in tables["applicants_by_nationality"]
    assert "eurostat.migr.asylum" in tables["applicants_by_nationality"]
    for text in ("start_year", "activity_year", "NULL is not zero"):
        assert text in tables["work_by_arrival_year"]
    assert "sector_code '-'" in tables["jobs_by_sector"]
    for table_id in ("weekly_pay_by_sector", "weekly_pay_by_country"):
        assert "statistic_code" in tables[table_id]
        assert "pay_group" in tables[table_id]
    for text in tables.values():
        assert "experimental" in text
