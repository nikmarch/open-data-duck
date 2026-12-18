from __future__ import annotations

import json
import re
from pathlib import Path

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "abs.data-api.labour-force"
TABLE_REF = "odd.abs.latest.labour_force"
SAMPLE_URL = (
    "https://data.api.abs.gov.au/rest/data/ABS,LF,1.0.0/M13+M3+M9.3.1599.20.AUS.M"
    "?startPeriod=2024-01&format=csvfilewithlabels"
)
SELECTED_COLUMNS = 'MEASURE, Measure_1 AS measure_name, TIME_PERIOD, OBS_VALUE, "Unit of Measure" AS unit'
BLOCKED_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
    "getvariable", "current_setting", "duckdb_settings", "duckdb_secrets",
}


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def test_abs_labour_force_is_a_cc_by_sdmx_csv_source_in_abs_namespace() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["license_url"] == "https://www.abs.gov.au/website-privacy-copyright-and-disclaimer"
    assert "CC BY 4.0" in source["attribution"]
    assert "LF 1.0.0" in source["attribution"]
    assert source["release"]["latest"] == {"method": "static-sdmx-api-csv-sample", "url": SAMPLE_URL}
    assert source["discovery"]["namespace"] == "odd.abs.latest"
    assert [table["id"] for table in source["tables"]] == ["labour_force"]
    for legacy_field in ("duckdb", "description", "homepage", "ai", "tags", "topics"):
        assert legacy_field not in source


def test_abs_labour_force_validation_pair_uses_keyed_url_and_facade() -> None:
    [table] = _source()["tables"]
    [validation] = table["validations"]

    assert table["ref"] == TABLE_REF
    assert validation["id"] == TABLE_REF
    assert validation["compare"] == "exact"
    assert validation["order_by"] == ["TIME_PERIOD DESC", "MEASURE"]
    assert validation["limit"] == 6
    assert f"read_csv_auto('{SAMPLE_URL}', header = true)" in validation["direct_sql"]
    assert f"FROM {TABLE_REF}" in validation["odd_sql"]
    for sql in (validation["direct_sql"], validation["odd_sql"]):
        assert SELECTED_COLUMNS in sql
        assert "ORDER BY TIME_PERIOD DESC, MEASURE" in sql
        assert "LIMIT 6;" in sql


def test_abs_labour_force_hints_cover_selected_columns_and_caveats() -> None:
    [table] = _source()["tables"]
    hints = table["columns_hint"]
    for column in ("MEASURE", "Measure_1", "TIME_PERIOD", "OBS_VALUE", "Unit of Measure", "UNIT_MULT", "TSEST"):
        assert column in hints
    assert all("<" not in key for key in hints)
    warnings = "\n".join(table["warnings"])
    assert "thousands" in warnings
    assert "404" in warnings and "ABS,LF,1.0.0" in warnings
    assert "405" in warnings
    assert "102 rows" in warnings
    assert any("1978" in item for item in table["ask_for"])


def test_abs_labour_force_discovery_sql_is_safe_and_reader_options_parse() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]
    assert "'labour_force' AS name" in discover_sql
    assert "'read_csv_auto' AS reader" in discover_sql
    assert f"'{SAMPLE_URL}' AS path" in discover_sql
    assert ";" not in discover_sql.rstrip().rstrip(";")
    tokens = set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower()))
    assert not tokens & BLOCKED_TOKENS
    start = discover_sql.index("'{") + 1
    end = discover_sql.index("}'", start) + 1
    assert json.loads(discover_sql[start:end]) == {"header": True}
