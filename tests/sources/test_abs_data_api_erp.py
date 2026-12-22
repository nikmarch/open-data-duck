from __future__ import annotations

import json
import re
from pathlib import Path

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "abs.data-api.erp"
STATE_REF = "odd.abs.latest.erp_quarterly_state"
AGE_SEX_REF = "odd.abs.latest.erp_quarterly_by_age_sex"
STATE_URL = "https://data.api.abs.gov.au/rest/data/ABS,ERP_Q,1.0.0/1.3.TOT..Q?format=csvfilewithlabels"
STATE_VALIDATION_URL = (
    "https://data.api.abs.gov.au/rest/data/ABS,ERP_Q,1.0.0/1.3.TOT.AUS+1+2+3.Q"
    "?startPeriod=2025-Q3&endPeriod=2025-Q4&format=csvfilewithlabels"
)
AGE_SEX_URL = (
    "https://data.api.abs.gov.au/rest/data/ABS,ERP_Q,1.0.0/....Q"
    "?startPeriod=2025-Q1&format=csvfilewithlabels"
)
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


def test_abs_erp_is_a_cc_by_sdmx_csv_source_in_abs_namespace() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["license_url"] == "https://www.abs.gov.au/website-privacy-copyright-and-disclaimer"
    assert "CC BY 4.0" in source["attribution"]
    assert "ERP_Q 1.0.0" in source["attribution"]
    assert source["release"]["latest"] == {"method": "static-sdmx-api-csv-sample", "url": STATE_URL}
    assert source["discovery"]["namespace"] == "odd.abs.latest"
    assert [table["id"] for table in source["tables"]] == ["erp_quarterly_state", "erp_quarterly_by_age_sex"]
    for legacy_field in ("duckdb", "description", "homepage", "ai", "tags", "topics"):
        assert legacy_field not in source


def test_abs_erp_state_validation_pair_uses_keyed_url_and_filtered_facade() -> None:
    table = _table("erp_quarterly_state")
    [validation] = table["validations"]

    assert table["ref"] == STATE_REF
    assert table["rows_basis"] == "sample"
    assert validation["id"] == STATE_REF
    assert validation["compare"] == "exact"
    assert validation["order_by"] == ["TIME_PERIOD", "REGION"]
    assert validation["limit"] == 8
    assert f"read_csv_auto('{STATE_VALIDATION_URL}', header = true)" in validation["direct_sql"]
    assert f"FROM {STATE_REF}" in validation["odd_sql"]
    assert "WHERE TIME_PERIOD IN ('2025-Q3', '2025-Q4') AND REGION IN ('AUS', '1', '2', '3')" in validation["odd_sql"]
    for sql in (validation["direct_sql"], validation["odd_sql"]):
        assert "SELECT TIME_PERIOD, REGION, OBS_VALUE" in sql
        assert "ORDER BY TIME_PERIOD, REGION" in sql
        assert "LIMIT 8;" in sql


def test_abs_erp_age_sex_validation_pair_pins_one_quarter_region_and_measure() -> None:
    table = _table("erp_quarterly_by_age_sex")
    [validation] = table["validations"]

    assert table["ref"] == AGE_SEX_REF
    assert table["rows_basis"] == "sample"
    assert validation["id"] == AGE_SEX_REF
    assert validation["compare"] == "exact"
    assert validation["order_by"] == ["SEX", "AGE"]
    assert validation["limit"] == 15
    assert f"read_csv_auto('{AGE_SEX_URL}', header = true)" in validation["direct_sql"]
    assert f"FROM {AGE_SEX_REF}" in validation["odd_sql"]
    for sql in (validation["direct_sql"], validation["odd_sql"]):
        assert "SELECT SEX, AGE, CAST(OBS_VALUE AS BIGINT) AS persons" in sql
        assert "WHERE TIME_PERIOD = '2025-Q4' AND REGION = 'AUS' AND MEASURE = 1" in sql
        assert "AGE IN ('0', '1', '99', '100', 'TOT')" in sql
        assert "ORDER BY SEX, AGE" in sql
        assert "LIMIT 15;" in sql


def test_abs_erp_hints_cover_selected_columns_and_caveats() -> None:
    state = _table("erp_quarterly_state")
    for column in ("MEASURE", "SEX", "AGE", "REGION", "Region_1", "TIME_PERIOD", "OBS_VALUE", "UNIT_MEASURE"):
        assert column in state["columns_hint"]
    assert all("<" not in key for key in state["columns_hint"])
    state_warnings = "\n".join(state["warnings"])
    assert "AUS" in state_warnings
    assert "404" in state_warnings and "ABS,ERP_Q,1.0.0" in state_warnings
    assert "405" in state_warnings
    assert "1,620 rows" in state_warnings
    assert "revised" in state_warnings
    assert any("1981" in item for item in state["ask_for"])

    age_sex = _table("erp_quarterly_by_age_sex")
    age_sex_hints = age_sex["columns_hint"]
    for column in ("MEASURE", "SEX", "AGE", "REGION", "TIME_PERIOD", "OBS_VALUE", "UNIT_MEASURE", "OBS_STATUS"):
        assert column in age_sex_hints
    assert "TOT" in age_sex_hints["AGE"] and "8599" in age_sex_hints["AGE"]
    age_sex_warnings = "\n".join(age_sex["warnings"])
    assert "one MEASURE" in age_sex_warnings
    assert "double counts" in age_sex_warnings and "55,576,176" in age_sex_warnings
    assert "2025-Q1" in age_sex_warnings
    assert "58,320 rows" in age_sex_warnings
    assert any("2025-Q1" in item for item in age_sex["ask_for"])


def test_abs_erp_discovery_sql_is_safe_and_reader_options_parse() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]
    assert "'erp_quarterly_state' AS name" in discover_sql
    assert "'erp_quarterly_by_age_sex' AS name" in discover_sql
    assert discover_sql.count("'read_csv_auto' AS reader") == 2
    assert f"'{STATE_URL}' AS path" in discover_sql
    assert f"'{AGE_SEX_URL}' AS path" in discover_sql
    assert ";" not in discover_sql.rstrip().rstrip(";")
    tokens = set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower()))
    assert not tokens & BLOCKED_TOKENS
    for match in re.finditer(r"'(\{.*?\})' AS reader_options", discover_sql):
        assert json.loads(match.group(1)) == {"header": True}
