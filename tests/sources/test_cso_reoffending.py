from __future__ import annotations

import re
from pathlib import Path

import duckdb

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "cso.reoffending"
NAMESPACE = "odd.cso_reoffending.latest"
CUBE_URL = "https://ws.cso.ie/public/api.restful/PxStat.Data.Cube_API.ReadDataset/{cube}/CSV/1.0/en"
CUBES = {
    "prison_reoffending": "PRA02",
    "prison_reoffending_by_offence": "PRA12",
    "prison_reoffending_by_county": "PRA19",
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


def _read_fixture(tmp_path: Path, table_id: str, dimension: tuple[str, str], rows: list[tuple]) -> duckdb.DuckDBPyConnection:
    # Like the PxStat export: a byte order mark, CRLF rows, every field quoted.
    header = ("STATISTIC", "Statistic Label", "TLIST(A1)", "Year", *dimension, "UNIT", "VALUE")
    fixture = tmp_path / f"{table_id}.csv"
    text = "".join(",".join(f'"{field}"' for field in row) + "\r\n" for row in [header, *rows])
    fixture.write_bytes(text.encode("utf-8-sig"))
    connection = duckdb.connect()
    sql = _facades()[table_id].replace(CUBE_URL.format(cube=CUBES[table_id]), str(fixture))
    connection.execute(f"CREATE TABLE facade AS {sql}")
    return connection


def test_cso_reoffending_is_a_cc_by_httpfs_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["categories"] == ["crime-justice"]
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["license_url"] == "https://www.cso.ie/en/aboutus/whoweare/copyrightpolicy/"
    assert "CC BY 4.0" in source["attribution"]
    assert source["discovery"]["namespace"] == NAMESPACE
    assert [table["id"] for table in source["tables"]] == list(CUBES) == list(_facades())


def test_cso_reoffending_discovery_sql_is_safe() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]

    assert ";" not in discover_sql
    assert not set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower())) & BLOCKED_TOKENS


def test_cso_reoffending_validation_pairs_read_the_facade_table() -> None:
    facades = _facades()
    for table in _source()["tables"]:
        url = CUBE_URL.format(cube=CUBES[table["id"]])
        [validation] = table["validations"]
        assert table["ref"] == validation["id"] == f"{NAMESPACE}.{table['id']}"
        assert url in validation["direct_sql"]
        assert url in facades[table["id"]]
        assert f"FROM {table['ref']}" in validation["odd_sql"]
        assert "read_csv" not in validation["odd_sql"]


def test_cso_reoffending_columns_match_the_hints(tmp_path: Path) -> None:
    dimensions = {
        "prison_reoffending": ("C02196V02652", "State"),
        "prison_reoffending_by_offence": ("C02480V03003", "Offence relating to custodial period"),
        "prison_reoffending_by_county": ("C03788V04538", "Region and County"),
    }
    for table in _source()["tables"]:
        connection = _read_fixture(
            tmp_path, table["id"], dimensions[table["id"]], [("X", "Label", "2023", "2023", "-", "A", "Number", "1")]
        )
        schema = {name: column_type for name, column_type, *_ in connection.execute("DESCRIBE facade").fetchall()}
        assert list(schema) == list(table["columns_hint"])
        assert (schema["year"], schema["value"]) == ("INTEGER", "DOUBLE")


def test_cso_reoffending_unfinished_follow_up_is_null_not_zero(tmp_path: Path) -> None:
    connection = _read_fixture(
        tmp_path,
        "prison_reoffending",
        ("C02196V02652", "State"),
        [
            ("PRA02C04", "Rate of re-offending within 3 years", "2020", "2020", "-", "State", "%", "58"),
            ("PRA02C04", "Rate of re-offending within 3 years", "2021", "2021", "-", "State", "%", ""),
        ],
    )
    assert connection.execute("SELECT year, value FROM facade ORDER BY year").fetchall() == [(2020, 58.0), (2021, None)]


def test_cso_reoffending_offence_codes_keep_leading_zeros(tmp_path: Path) -> None:
    connection = _read_fixture(
        tmp_path,
        "prison_reoffending_by_offence",
        ("C02480V03003", "Offence relating to custodial period"),
        [
            ("PRA12C01", "Re-offended within 1 year", "2023", "2023", "07", "Burglary and related offences (07)", "Number", "91"),
            ("PRA12C01", "Re-offended within 1 year", "2023", "2023", "200", "All offences (200)", "Number", "1251"),
        ],
    )
    assert connection.execute("SELECT offence_code, value FROM facade ORDER BY 1").fetchall() == [("07", 91.0), ("200", 1251.0)]


def test_cso_reoffending_area_level_separates_state_regions_and_counties(tmp_path: Path) -> None:
    label = "Rate of re-offending within 1 year"
    connection = _read_fixture(
        tmp_path,
        "prison_reoffending_by_county",
        ("C03788V04538", "Region and County"),
        [
            ("PRA19C04", label, "2019", "2019", "IE0", "Ireland", "%", "44.6"),
            ("PRA19C04", label, "2019", "2019", "42C5C2A5-2D71-4BD1-BDB5-BD7D3198CD78", "Mid-West", "%", "50"),
            ("PRA19C04", label, "2019", "2019", "2ae19629-1440-13a3-e055-000000000001", "Co. Limerick", "%", "51"),
        ],
    )
    assert connection.execute("SELECT area, area_level, value FROM facade ORDER BY area_level").fetchall() == [
        ("Co. Limerick", "county", 51.0),
        ("Mid-West", "region", 50.0),
        ("Ireland", "state", 44.6),
    ]


def test_cso_reoffending_warns_about_source_errors_and_overlapping_rows() -> None:
    tables = {table["id"]: "\n".join(table["warnings"]) for table in _source()["tables"]}

    assert "2021 to 2023" in tables["prison_reoffending"]
    assert "'200'" in tables["prison_reoffending_by_offence"]
    for text in ("South-East", "Co. Dublin 2022", "area_level", "41.9%"):
        assert text in tables["prison_reoffending_by_county"]
