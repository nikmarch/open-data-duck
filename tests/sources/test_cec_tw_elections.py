from __future__ import annotations

import re
from pathlib import Path

import duckdb

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "cec_tw.elections"
NAMESPACE = "odd.cec_tw.latest"
TABLE_IDS = ["president_2024_station_votes", "president_2024_station_turnout"]
THEME_2024 = "4d83db17c1707e3defae5dc4d4e9c800"
# County/city files of the 2024 presidential election, from its own C-level file.
COUNTIES_2024 = [
    "09_007", "09_020", "10_002", "10_004", "10_005", "10_007", "10_008", "10_009", "10_010", "10_013", "10_014",
    "10_015", "10_016", "10_017", "10_018", "10_020", "63_000", "64_000", "65_000", "66_000", "67_000", "68_000",
]
TICKET_FIELDS = [
    "prv_code", "city_code", "area_code", "dept_code", "li_code", "tbox_no", "cand_no", "ticket_num", "ticket_percent",
    "is_victor", "ris_prv_code", "ris_city_code", "ris_area_code", "ris_dept_code", "area_name", "cand_id", "cand_name",
    "cand_sex", "cand_birthyear", "cand_edu", "party_code", "party_name", "is_current", "is_vice",
]
PROFILE_FIELDS = [
    "prv_code", "city_code", "area_code", "dept_code", "li_code", "tbox_no", "valid_ticket", "invalid_ticket",
    "vote_ticket", "votable_population", "population", "cand_num", "elected_num", "cand_male_num", "cand_female_num",
    "elected_male_num", "elected_female_num", "elect_to_population", "vote_to_elect", "elected_to_cand", "area_name",
    "ris_prv_code", "ris_city_code", "ris_area_code", "ris_dept_code",
]
BLOCKED_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
    "getvariable", "current_setting", "duckdb_settings", "duckdb_secrets",
}


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _tables() -> dict[str, dict]:
    return {table["id"]: table for table in _source()["tables"]}


def _discovery_rows(release: str) -> dict[str, tuple]:
    discover_sql = _source()["discovery"]["discover_sql"].replace("{release}", release)
    rows = duckdb.connect().execute(discover_sql.rstrip().rstrip(";")).fetchall()
    return {row[0]: row for row in rows}


def _struct_fields(sql: str) -> list[str]:
    struct = re.search(r"STRUCT\((.*?)\)\[\]", sql)
    assert struct is not None
    return [part.strip().split(" ")[0] for part in struct.group(1).split(",")]


def test_cec_tw_is_an_open_license_source_with_an_election_release() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["license_url"] == "https://data.gov.tw/license"
    assert "中央選舉委員會" in source["attribution"] and "政府資料開放授權條款-第1版" in source["attribution"]
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["discovery"]["namespace"] == NAMESPACE
    assert list(_tables()) == TABLE_IDS

    latest = source["release"]["latest"]
    assert latest["resolve_sql"].strip() == "SELECT 'p2024' AS release;"
    assert latest["source_release"] == "2024-01-13"


def test_cec_tw_discovery_sql_is_safe_and_lists_every_county_file() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]
    # Native ValidateSourceControlledSql rejects semicolons and blocked tokens
    # anywhere in the discovery SQL and in each returned table SQL.
    assert discover_sql.count(";") == 1
    assert not set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower())) & BLOCKED_TOKENS

    rows = _discovery_rows("p2024")
    assert set(rows) == set(TABLE_IDS)
    for table_id, kind, fields in (
        ("president_2024_station_votes", "tickets", TICKET_FIELDS),
        ("president_2024_station_turnout", "profiles", PROFILE_FIELDS),
    ):
        name, reader, path, layer, options = rows[table_id]
        assert reader == "sql" and layer is None and options is None
        assert ";" not in path
        assert not set(re.findall(r"[A-Za-z0-9_]+", path.lower())) & BLOCKED_TOKENS
        # Every JSON key must be listed or the strict MAP/STRUCT cast fails.
        assert _struct_fields(path) == fields
        urls = re.findall(r"'(https://[^']+)'", path)
        assert urls == [
            f"https://db.cec.gov.tw/static/elections/data/{kind}/ELC/P0/00/{THEME_2024}/T/{county}_00_000_0000.json"
            for county in COUNTIES_2024
        ]
        assert "maximum_object_size = 200000000" in path
        duckdb.connect().execute(f"EXPLAIN {path}")


def test_cec_tw_unknown_election_has_no_paths() -> None:
    rows = _discovery_rows("p2020")
    assert set(rows) == set(TABLE_IDS)
    assert all(row[2] is None for row in rows.values())


def test_cec_tw_tables_have_hints_and_matching_validation_pairs() -> None:
    tables = _tables()
    assert set(tables["president_2024_station_votes"]["columns_hint"]) == set(TICKET_FIELDS)
    assert set(tables["president_2024_station_turnout"]["columns_hint"]) == set(PROFILE_FIELDS)
    assert any("trim(is_vice) = ''" in warning for warning in tables["president_2024_station_votes"]["warnings"])

    for table_id, table in tables.items():
        assert table["ref"] == f"{NAMESPACE}.{table_id}"
        (validation,) = table["validations"]
        assert validation["id"] == f"odd.cec_tw.p2024.{table_id}"
        assert validation["release"] == "p2024"
        assert f"FROM {validation['id']}" in validation["odd_sql"]
        direct_select = validation["direct_sql"].split("\nSELECT ")[-1].split("\nFROM")[0]
        odd_select = validation["odd_sql"].split("\nSELECT ")[-1].split("\nFROM")[0]
        assert direct_select == odd_select
        assert validation["direct_sql"].split("\nWHERE ")[-1] == validation["odd_sql"].split("\nWHERE ")[-1]
