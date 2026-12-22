from __future__ import annotations

import json
import re
from pathlib import Path

import duckdb

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "usda.ers.food-environment-atlas"
NAMESPACE = "odd.usda_ers_fea.x2025"
ZIP_URL = "https://www.ers.usda.gov/media/5570/food-environment-atlas-csv-files.zip"
DATA_PATH = f"zip://{ZIP_URL}/StateAndCountyData.csv"
VARIABLES_PATH = f"zip://{ZIP_URL}/VariableList.csv"
BLOCKED_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
    "getvariable", "current_setting", "duckdb_settings", "duckdb_secrets",
}
DATA_COLUMNS = ["FIPS", "State", "County", "Variable_Code", "Value"]
VARIABLE_COLUMNS = ["Variable_Name", "Category_Name", "Category_Code", "Subcategory_Name", "Variable_Code", "Units"]


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _table(table_id: str) -> dict:
    return next(table for table in _source()["tables"] if table["id"] == table_id)


def test_usda_ers_fea_is_a_pinned_2025_zipfs_csv_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["requirements"] == {
        "duckdb_extensions": ["httpfs", {"name": "zipfs", "repository": "community"}]
    }
    assert source["license_url"] == "https://creativecommons.org/licenses/by/4.0/"
    assert "CC BY 4.0" in source["attribution"]
    assert "StateAndCountyData.csv" in source["attribution"]
    assert source["release"]["latest"]["method"] == "static-zip-member"
    assert source["release"]["latest"]["url"] == ZIP_URL
    assert source["release"]["latest"]["source_release"] == "2025"
    assert source["discovery"]["namespace"] == NAMESPACE
    assert [table["id"] for table in source["tables"]] == ["state_county_data", "variable_list"]
    assert [table["ref"] for table in source["tables"]] == [
        f"{NAMESPACE}.state_county_data",
        f"{NAMESPACE}.variable_list",
    ]


def test_usda_ers_fea_discovery_exposes_both_zip_members() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]

    assert "'state_county_data' AS name" in discover_sql
    assert "'variable_list'" in discover_sql
    assert "'read_csv' AS reader" in discover_sql
    assert f"'{DATA_PATH}' AS path" in discover_sql
    assert f"'{VARIABLES_PATH}'" in discover_sql
    options = re.findall(r"'(\{.*?\})'", discover_sql)
    assert [json.loads(option) for option in options] == [{"header": True}, {"header": True}]
    assert ";" not in discover_sql.rstrip().rstrip(";")
    tokens = set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower()))
    assert not tokens & BLOCKED_TOKENS


def test_usda_ers_fea_discovery_rows_parse_in_plain_duckdb() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]

    rows = duckdb.connect().execute(discover_sql).fetchall()

    assert [(row[0], row[1], row[2]) for row in rows] == [
        ("state_county_data", "read_csv", DATA_PATH),
        ("variable_list", "read_csv", VARIABLES_PATH),
    ]


def test_usda_ers_fea_state_county_validation_pair_matches_issue() -> None:
    table = _table("state_county_data")
    validation = table["validations"][0]

    assert table["rows_estimate"] == 957753
    assert table["rows_basis"] == "full"
    assert validation["id"] == table["ref"] == f"{NAMESPACE}.state_county_data"
    assert validation["release"] == "x2025"
    assert validation["source_release"] == "2025"
    assert validation["compare"] == "exact"
    assert validation["order_by"] == ["FIPS"]
    assert validation["limit"] == 10
    assert f"read_csv('{DATA_PATH}')" in validation["direct_sql"]
    assert "zipfs" in validation["direct_sql"]
    assert f"FROM {table['ref']}" in validation["odd_sql"]
    assert "zipfs" not in validation["odd_sql"]
    for sql in (validation["direct_sql"], validation["odd_sql"]):
        assert "SELECT FIPS, State, County, Variable_Code, Value" in sql
        assert "WHERE State = 'AK' AND Variable_Code = 'PCT_LACCESS_POP19'" in sql
        assert "ORDER BY FIPS" in sql
        assert "LIMIT 10" in sql


def test_usda_ers_fea_variable_list_validation_pair_matches_issue() -> None:
    table = _table("variable_list")
    validation = table["validations"][0]

    assert table["rows_estimate"] == 304
    assert validation["id"] == table["ref"] == f"{NAMESPACE}.variable_list"
    assert validation["release"] == "x2025"
    assert validation["source_release"] == "2025"
    assert validation["compare"] == "exact"
    assert validation["order_by"] == ["Variable_Code"]
    assert validation["limit"] == 5
    assert f"read_csv('{VARIABLES_PATH}')" in validation["direct_sql"]
    assert f"FROM {table['ref']}" in validation["odd_sql"]
    assert "zipfs" not in validation["odd_sql"]
    for sql in (validation["direct_sql"], validation["odd_sql"]):
        assert "WHERE Category_Code = 'ACCESS'" in sql
        assert "ORDER BY Variable_Code" in sql


def test_usda_ers_fea_columns_hints_match_published_headers() -> None:
    """The source-contract canary compares columns_hint keys against the live schema."""
    data = _table("state_county_data")
    variables = _table("variable_list")

    assert list(data["columns_hint"]) == DATA_COLUMNS
    assert list(variables["columns_hint"]) == VARIABLE_COLUMNS

    data_warnings = "\n".join(data["warnings"]).casefold()
    assert "value > -8888" in data_warnings
    assert "-9999" in data_warnings
    assert "fips = 'n/a'" in data_warnings
    assert "always filter variable_code" in data_warnings
    assert "county rows only" in data_warnings
    assert "media/5559" in data_warnings
    assert "zipfs" in data_warnings

    variable_warnings = "\n".join(variables["warnings"]).casefold()
    assert "304 rows" in variable_warnings
    assert "trailing space" in variable_warnings
