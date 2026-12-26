from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "eurostat.apro.animal-production"
NAMESPACE = "odd.eurostat_apro.latest"
BASE_URL = "https://ec.europa.eu/eurostat/api/dissemination/sdmx/2.1/data/"
TABLES = {
    "livestock_cattle": ("apro_mt_lscatl", ("month", "animals", "unit")),
    "meat_slaughtering": ("apro_mt_pann", ("meatitem", "meat", "unit")),
    "dairy_products": ("apro_mk_cola", ("milkitem", "dairyprod", "unit")),
}
BLOCKED_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
    "getvariable", "current_setting", "duckdb_settings", "duckdb_secrets",
}


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _table(table_id: str) -> dict:
    return next(table for table in _source()["tables"] if table["id"] == table_id)


def _columns(dimensions: tuple[str, ...]) -> dict[str, str]:
    names = ("dataflow", "last_updated", "freq", *dimensions, "geo", "time_period", "obs_value", "obs_flag", "conf_status")
    types = {"time_period": "BIGINT", "obs_value": "DOUBLE"}
    return {name: types.get(name, "VARCHAR") for name in names}


def test_source_metadata() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["license_url"] == "https://ec.europa.eu/eurostat/help/copyright-notice"
    assert "CC BY 4.0" in source["attribution"]
    assert source["discovery"]["namespace"] == NAMESPACE
    assert [table["id"] for table in source["tables"]] == list(TABLES)
    for code, _ in TABLES.values():
        assert code in source["attribution"]


@pytest.mark.parametrize("table_id", TABLES)
def test_validation_pair_compares_keyed_read_with_facade(table_id: str) -> None:
    code, dimensions = TABLES[table_id]
    table = _table(table_id)
    [validation] = table["validations"]

    assert table["ref"] == validation["id"] == f"{NAMESPACE}.{table_id}"
    assert table["rows_estimate"] > 0
    assert validation["compare"] == "exact"
    assert validation["source_release_floats"] is True
    assert f"read_csv_auto('{BASE_URL}{code}/A." in validation["direct_sql"]
    assert f"FROM {table['ref']}" in validation["odd_sql"]
    for name, dtype in _columns(dimensions).items():
        assert f"'{name}': '{dtype}'" in validation["direct_sql"]
    assert set(table["columns_hint"]) == set(_columns(dimensions))


def test_warnings_cover_the_traps_in_the_data() -> None:
    cattle = "\n".join(_table("livestock_cattle")["warnings"])
    assert "Always filter month" in cattle
    assert "Categories nest" in cattle

    meat = "\n".join(_table("meat_slaughtering")["warnings"])
    assert "both meatitem and unit" in meat
    assert "zero filler" in meat

    dairy = _table("dairy_products")
    assert "D1110D raw cows' milk delivered to dairies" in dairy["columns_hint"]["dairyprod"]
    assert "D7121 cheese" in dairy["columns_hint"]["dairyprod"]
    assert "not on one scale" in "\n".join(dairy["warnings"])


def test_discovery_sql_is_safe_and_reads_whole_datasets() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]
    assert ";" not in discover_sql.rstrip().rstrip(";")
    assert not set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower())) & BLOCKED_TOKENS

    options = [json.loads(match) for match in re.findall(r"'(\{.*\})' AS reader_options", discover_sql)]
    assert options == [{"header": True, "columns": _columns(dimensions)} for _, dimensions in TABLES.values()]
    for table_id, (code, _) in TABLES.items():
        assert f"'{table_id}' AS name" in discover_sql
        assert f"'{BASE_URL}{code}?format=SDMX-CSV' AS path" in discover_sql
