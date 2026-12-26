from __future__ import annotations

import json
import re
from pathlib import Path

import duckdb

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "iom.gpid.profiles"
NAMESPACE = "odd.iom_gpid.v1_0"
CSV_URL = (
    "https://data.humdata.org/dataset/71a5658e-d896-4d64-a8ff-a0b2b9441dcb"
    "/resource/a435a32e-9827-4016-b568-7c3425cff8c1/download/gpid-v1.0-country-level.csv"
)
EXPECTED_COLUMNS = {
    "Area": "VARCHAR",
    "AreaCode": "VARCHAR",
    "Year": "VARCHAR",
    "Cause": "VARCHAR",
    "Age": "DOUBLE",
    "Females": "DOUBLE",
    "Males": "DOUBLE",
    "Infants": "DOUBLE",
    "Children": "DOUBLE",
    "Elders": "DOUBLE",
    "Income": "DOUBLE",
    "Education": "DOUBLE",
    "Health": "DOUBLE",
    "Cropland": "DOUBLE",
    "GrazingLand": "DOUBLE",
    "UrbanLand": "DOUBLE",
}
BLOCKED_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
    "getvariable", "current_setting", "duckdb_settings", "duckdb_secrets",
}


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _discovery_rows() -> dict[str, tuple]:
    discover_sql = _source()["discovery"]["discover_sql"]
    rows = duckdb.connect().execute(discover_sql.rstrip().rstrip(";")).fetchall()
    return {row[0]: row for row in rows}


def _columns() -> dict[str, str]:
    return json.loads(_discovery_rows()["country_profiles"][4])["columns"]


def test_iom_gpid_is_a_pinned_v1_0_cc_by_hdx_csv_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "ckan"
    assert source["categories"][0] == "conflict-humanitarian"
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["license_url"] == "https://creativecommons.org/licenses/by/4.0/"
    assert "Beyer" in source["attribution"]
    assert "CC BY 4.0" in source["attribution"]
    assert "data.humdata.org/dataset/iom-global-profiles-for-internal-displacement-gpid" in source["attribution"]
    assert source["release"]["latest"]["url"] == CSV_URL
    assert source["release"]["latest"]["source_release"] == "1.0"
    assert source["discovery"]["namespace"] == NAMESPACE
    [table] = source["tables"]
    assert table["id"] == "country_profiles"
    assert table["ref"] == f"{NAMESPACE}.country_profiles"
    assert table["rows_estimate"] == 5881
    assert table["rows_basis"] == "full"
    assert re.fullmatch(r"\d{4}-\d{2}-\d{2}", str(table["rows_as_of"]))
    for legacy_field in ("duckdb", "description", "homepage", "ai", "tags", "topics"):
        assert legacy_field not in source


def test_iom_gpid_validation_pair_reads_the_same_csv_as_the_facade() -> None:
    [table] = _source()["tables"]
    [validation] = table["validations"]

    assert validation["id"] == table["ref"]
    assert validation["release"] == "v1_0"
    assert validation["source_release"] == "1.0"
    assert validation["compare"] == "exact"
    assert validation["order_by"] == ["Children DESC", "AreaCode"]
    assert f"'{CSV_URL}'" in validation["direct_sql"]
    assert "Year = '2018-2024'" in validation["direct_sql"]
    assert "Year = '2018-2024'" in validation["odd_sql"]
    assert f"FROM {table['ref']}" in validation["odd_sql"]
    assert "read_csv" not in validation["odd_sql"]
    for column, column_type in _columns().items():
        assert f"'{column}': '{column_type}'" in validation["direct_sql"]


def test_iom_gpid_discovery_row_is_safe_and_pins_every_column() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]

    tokens = set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower()))
    assert not tokens & BLOCKED_TOKENS
    assert discover_sql.count(";") == 1

    rows = _discovery_rows()
    assert set(rows) == {"country_profiles"}
    _, reader, path, layer, reader_options = rows["country_profiles"]
    assert (reader, path, layer) == ("read_csv", CSV_URL, None)
    options = json.loads(reader_options)
    assert options["header"] is True
    # Year holds both '2018' and the pooled '2018-2024', so it must stay VARCHAR;
    # every metric is a DOUBLE share, median or amount.
    assert options["columns"] == EXPECTED_COLUMNS


def test_iom_gpid_columns_hint_matches_reader_and_warns_about_modelled_profiles() -> None:
    [table] = _source()["tables"]

    assert list(table["columns_hint"]) == list(EXPECTED_COLUMNS)
    assert "2018-2024" in table["columns_hint"]["Year"]
    assert "AB9" in table["columns_hint"]["AreaCode"]
    for aggregate in ("All", "Disaster", "WeatherDisaster", "Mix disasters"):
        assert aggregate in table["columns_hint"]["Cause"]

    warnings = "\n".join(table["warnings"]).casefold()
    assert "modelled" in warnings
    assert "year is varchar" in warnings
    assert "'2018-2024'" in warnings
    assert "never sum or average across cause" in warnings
    assert "idmc.gidd" in warnings
    assert "v1.0" in warnings
