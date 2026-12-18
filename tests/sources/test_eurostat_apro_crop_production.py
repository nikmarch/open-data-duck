from __future__ import annotations

import json
import re
from pathlib import Path

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "eurostat.apro.crop-production"
TABLE_REF = "odd.eurostat_apro.latest.crop_production"
SAMPLE_URL = (
    "https://ec.europa.eu/eurostat/api/dissemination/sdmx/2.1/data/apro_cpsh1/"
    "A.C1110.AR_THS_HA+HPRD_HUMD_EU_THS_T+YLD_HUMD_EU_T_HA.FR+DE"
    "?format=SDMX-CSV&startPeriod=2020&endPeriod=2024"
)
COLUMNS = {
    "dataflow": "VARCHAR",
    "last_updated": "VARCHAR",
    "freq": "VARCHAR",
    "crops": "VARCHAR",
    "strucpro": "VARCHAR",
    "geo": "VARCHAR",
    "time_period": "BIGINT",
    "obs_value": "DOUBLE",
    "obs_flag": "VARCHAR",
    "conf_status": "VARCHAR",
}
SELECTED_COLUMNS = "crops, strucpro, geo, time_period, obs_value, obs_flag"
BLOCKED_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
    "getvariable", "current_setting", "duckdb_settings", "duckdb_secrets",
}


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def test_eurostat_apro_is_a_reusable_sdmx_csv_source_in_its_own_namespace() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["license_url"] == "https://ec.europa.eu/eurostat/help/copyright-notice"
    assert "apro_cpsh1" in source["attribution"]
    assert "2011/833/EU" in source["attribution"]
    assert source["release"]["latest"] == {"method": "static-sdmx-api-csv-sample", "url": SAMPLE_URL}
    assert source["discovery"]["namespace"] == "odd.eurostat_apro.latest"
    assert [table["id"] for table in source["tables"]] == ["crop_production"]
    for legacy_field in ("duckdb", "description", "homepage", "ai", "tags", "topics"):
        assert legacy_field not in source


def test_eurostat_apro_validation_pair_uses_keyed_url_and_facade() -> None:
    [table] = _source()["tables"]
    [validation] = table["validations"]

    assert table["ref"] == TABLE_REF
    assert validation["id"] == TABLE_REF
    assert validation["compare"] == "exact"
    assert validation["order_by"] == ["strucpro", "time_period"]
    assert validation["limit"] == 10
    assert f"read_csv_auto('{SAMPLE_URL}'" in validation["direct_sql"]
    assert f"FROM {TABLE_REF}" in validation["odd_sql"]
    for sql in (validation["direct_sql"], validation["odd_sql"]):
        assert SELECTED_COLUMNS in sql
        assert "WHERE geo = 'FR'" in sql
        assert "ORDER BY strucpro, time_period" in sql
        assert "LIMIT 10;" in sql
    for name, dtype in COLUMNS.items():
        assert f"'{name}': '{dtype}'" in validation["direct_sql"]


def test_eurostat_apro_hints_cover_columns_and_caveats() -> None:
    [table] = _source()["tables"]
    assert set(table["columns_hint"]) == set(COLUMNS)
    warnings = "\n".join(table["warnings"])
    assert "query-string dimension filters" in warnings
    assert "HTTP 400" in warnings and "YLD_HUMD_EU_T_HA" in warnings
    assert "hierarchical" in warnings
    assert "EU27_2020" in warnings
    assert "30 rows" in warnings


def test_eurostat_apro_discovery_sql_is_safe_and_reader_options_parse() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]
    assert "'crop_production' AS name" in discover_sql
    assert "'read_csv_auto' AS reader" in discover_sql
    assert f"'{SAMPLE_URL}' AS path" in discover_sql
    assert ";" not in discover_sql.rstrip().rstrip(";")
    tokens = set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower()))
    assert not tokens & BLOCKED_TOKENS
    start = discover_sql.index("'{") + 1
    end = discover_sql.index("}'", start) + 1
    assert json.loads(discover_sql[start:end]) == {"header": True, "columns": COLUMNS}
