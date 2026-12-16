from __future__ import annotations

import json
import re
from pathlib import Path

import duckdb

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "abs.data-api.agriculture"
NAMESPACE = "odd.abs.latest"
TABLES = {
    "broadacre_crops": ("AG_BROADACRE", ("BroadWheat_Prod_Levy", "BroadWheat_Area_Total")),
    "horticulture": ("AG_HORTICULTURE", ("HortAvocados_Area_Bear", "HortAvocados_Area_Total")),
}
COLUMNS = {
    "DATAFLOW": "VARCHAR",
    "DATAITEM": "VARCHAR",
    "REGION": "VARCHAR",
    "TIME_PERIOD": "VARCHAR",
    "OBS_VALUE": "DOUBLE",
    "UNIT_MEASURE": "VARCHAR",
    "OBS_STATUS": "VARCHAR",
    "OBS_COMMENT": "VARCHAR",
}
BLOCKED_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
    "getvariable", "current_setting", "duckdb_settings", "duckdb_secrets",
}


def _url(dataflow: str) -> str:
    return f"https://data.api.abs.gov.au/rest/data/ABS,{dataflow},1.0.1/all?startPeriod=2022&format=csvfile"


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def test_abs_agriculture_is_a_cc_by_sdmx_csv_source_in_abs_namespace() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["license_url"] == "https://www.abs.gov.au/website-privacy-copyright-and-disclaimer"
    assert "CC BY 4.0" in source["attribution"]
    assert source["discovery"]["namespace"] == NAMESPACE
    assert [table["id"] for table in source["tables"]] == list(TABLES)
    for legacy_field in ("duckdb", "description", "homepage", "ai", "tags", "topics"):
        assert legacy_field not in source


def test_abs_agriculture_validation_pairs_use_keyed_urls_and_facades() -> None:
    for table in _source()["tables"]:
        dataflow, items = TABLES[table["id"]]
        [validation] = table["validations"]
        assert table["ref"] == f"{NAMESPACE}.{table['id']}"
        assert validation["id"] == table["ref"]
        assert validation["compare"] == "exact"
        assert validation["order_by"] == ["DATAITEM", "TIME_PERIOD"]
        assert validation["limit"] == 6
        assert f"https://data.api.abs.gov.au/rest/data/ABS,{dataflow},1.0.1/{items[0]}+{items[1]}.AUS" in validation["direct_sql"]
        assert "'REGION': 'VARCHAR'" in validation["direct_sql"]
        assert f"FROM {table['ref']}" in validation["odd_sql"]
        assert f"DATAITEM IN ('{items[0]}', '{items[1]}') AND REGION = 'AUS'" in validation["odd_sql"]
        for sql in (validation["direct_sql"], validation["odd_sql"]):
            assert "SELECT DATAITEM, REGION, TIME_PERIOD, OBS_VALUE, UNIT_MEASURE" in sql
            assert "ORDER BY DATAITEM, TIME_PERIOD" in sql
        for column in COLUMNS:
            assert column in table["columns_hint"]
        warnings = "\n".join(table["warnings"]).casefold()
        assert "double counts" in warnings
        assert "varchar" in warnings
        assert "1.0.1" in warnings


def test_abs_agriculture_discovery_rows_force_region_varchar() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]
    rows = duckdb.connect().execute(discover_sql.rstrip().rstrip(";")).fetchall()
    assert [(name, reader, path) for name, reader, path, _, _ in rows] == [
        (name, "read_csv", _url(dataflow)) for name, (dataflow, _) in TABLES.items()
    ]
    for _, _, _, layer, options in rows:
        assert layer is None
        assert json.loads(options) == {"header": True, "columns": COLUMNS}


def test_abs_agriculture_discover_sql_avoids_blocked_tokens() -> None:
    tokens = set(re.findall(r"[A-Za-z0-9_]+", _source()["discovery"]["discover_sql"].lower()))
    assert not tokens & BLOCKED_TOKENS
