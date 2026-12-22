from __future__ import annotations

import re
from pathlib import Path

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "moi_qa.traffic"
NAMESPACE = "odd.moi_qa.latest"
EXPORT_BASE = "https://www.data.gov.qa/api/explore/v2.1/catalog/datasets/"
ACCIDENT_URL = f"{EXPORT_BASE}accident/exports/parquet"
VEHICLE_URL = f"{EXPORT_BASE}vehicle/exports/parquet"
# The direct side reads a year-bounded ODSQL export (the full export takes ~70 s);
# the facade reads the full export and filters in SQL.
ACCIDENT_2024_URL = f"{ACCIDENT_URL}?where=accident_year%3Ddate%272024%27"

ACCIDENT_COLUMNS = [
    "accident_year", "accident_time", "weather", "road_status", "road_type",
    "accident_classification", "accident_nature", "accident_reason", "city", "zone", "street",
    "accident_severity", "death_count", "birth_year_of_accident_perpetr",
    "nationality_group_of_accident", "total",
]
# Upstream vehicle columns carry a transliterated Arabic duplicate of every label;
# the facade renames those to *_ar.
VEHICLE_ARABIC_ALIASES = {
    "nw_llwh": "plate_type_ar",
    "hl_lmrkb": "vehicle_status_ar",
    "nw_lmlk": "owner_type_ar",
    "mw_shr_dhwy_l_q": "handicap_flag_ar",
    "ljns": "gender_ar",
    "mjmw_ljnsy": "nationality_group_ar",
}
VEHICLE_COLUMNS = [
    "model_year", "plate_type", "plate_type_ar", "vehicle_manufacturer", "vehicle_status",
    "vehicle_status_ar", "owner_type", "owner_type_ar", "handicap_flag", "handicap_flag_ar",
    "gender", "gender_ar", "nationality_group", "nationality_group_ar", "birth_year",
    "number_of_vehicles",
]
BLOCKED_SOURCE_SQL_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
    "getvariable", "current_setting", "duckdb_settings", "duckdb_secrets",
}


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _table(table_id: str) -> dict:
    return next(table for table in _source()["tables"] if table["id"] == table_id)


def test_moi_qa_traffic_is_a_cc_by_opendatasoft_parquet_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "parquet"
    assert source["license_url"] == "https://creativecommons.org/licenses/by/4.0/"
    assert "Ministry of Interior" in source["authority"]
    assert "data.gov.qa" in source["authority"]
    assert "Ministry of Interior, State of Qatar" in source["attribution"]
    assert "CC BY 4.0" in source["attribution"]
    assert "data.gov.qa/pages/terms-of-use" in source["attribution"]
    assert "*_ar" in source["attribution"]
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["release"]["latest"] == {"method": "static-parquet", "url": ACCIDENT_URL}
    assert source["discovery"]["namespace"] == NAMESPACE
    assert [table["id"] for table in source["tables"]] == ["traffic_accidents", "registered_vehicles"]


def test_moi_qa_traffic_discovery_reads_the_opendatasoft_exports() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]

    assert "SELECT 'traffic_accidents' AS name" in discover_sql
    assert "'read_parquet' AS reader" in discover_sql
    assert f"'{ACCIDENT_URL}' AS path" in discover_sql
    assert "SELECT 'registered_vehicles' AS name" in discover_sql
    assert "'sql' AS reader" in discover_sql
    assert f"read_parquet(''{VEHICLE_URL}'')" in discover_sql
    for upstream, alias in VEHICLE_ARABIC_ALIASES.items():
        assert f"{upstream} AS {alias}" in discover_sql
    assert discover_sql.count(";") == 1
    assert "?where=" not in discover_sql  # the facade is the full table, not a fixed year
    assert "http://" not in discover_sql

    # The native source-SQL validator tokenizes on non-alphanumerics, ignoring string literals;
    # the URL path segment is 'exports', which must never collapse to the blocked token 'export'.
    tokens = set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower()))
    assert "exports" in tokens
    assert not tokens & BLOCKED_SOURCE_SQL_TOKENS


def test_moi_qa_traffic_columns_hint_match_facade_columns() -> None:
    accidents = _table("traffic_accidents")
    assert accidents["ref"] == f"{NAMESPACE}.traffic_accidents"
    assert list(accidents["columns_hint"]) == ACCIDENT_COLUMNS
    assert accidents["columns_hint"]["accident_year"].startswith("DATE ")
    assert accidents["columns_hint"]["total"].startswith("BIGINT ")
    assert accidents["rows_basis"] == "full"
    assert accidents["rows_estimate"] == 1000500

    vehicles = _table("registered_vehicles")
    assert vehicles["ref"] == f"{NAMESPACE}.registered_vehicles"
    assert list(vehicles["columns_hint"]) == VEHICLE_COLUMNS
    assert vehicles["columns_hint"]["model_year"].startswith("DATE ")
    assert vehicles["columns_hint"]["number_of_vehicles"].startswith("BIGINT ")
    for upstream, alias in VEHICLE_ARABIC_ALIASES.items():
        assert upstream in vehicles["columns_hint"][alias]
    assert not set(VEHICLE_ARABIC_ALIASES) & set(vehicles["columns_hint"])
    assert vehicles["rows_basis"] == "full"
    assert vehicles["rows_estimate"] == 266077


def test_moi_qa_traffic_accident_validation_uses_a_year_bounded_export() -> None:
    table = _table("traffic_accidents")
    [validation] = table["validations"]

    assert validation["id"] == table["ref"]
    assert validation["release"] == "latest"
    assert validation["source_release_floats"] is True
    assert validation["compare"] == "exact"
    assert validation["order_by"] == ["accident_severity NULLS LAST"]
    assert validation["limit"] == 10
    assert f"read_parquet('{ACCIDENT_2024_URL}')" in validation["direct_sql"]
    assert "LOAD httpfs;" in validation["direct_sql"]
    assert "WHERE" not in validation["direct_sql"]  # the year filter lives in the ODSQL URL
    assert f"FROM {table['ref']}" in validation["odd_sql"]
    assert "WHERE accident_year = DATE '2024-01-01'" in validation["odd_sql"]
    assert "read_parquet" not in validation["odd_sql"]
    assert "ATTACH ':memory:' AS odd (TYPE open_data_duck);" in validation["odd_sql"]
    for sql_field in ("direct_sql", "odd_sql"):
        assert "sum(total) AS accidents, sum(death_count) AS deaths" in validation[sql_field]
        assert "GROUP BY accident_severity" in validation[sql_field]
        assert "ORDER BY accident_severity NULLS LAST" in validation[sql_field]
        assert "LIMIT 10" in validation[sql_field]
        assert "count(*)" not in validation[sql_field]


def test_moi_qa_traffic_vehicle_validation_matches_facade_shape() -> None:
    table = _table("registered_vehicles")
    [validation] = table["validations"]

    assert validation["id"] == table["ref"]
    assert validation["release"] == "latest"
    assert validation["source_release_floats"] is True
    assert validation["compare"] == "exact"
    assert validation["order_by"] == ["model_year DESC", "vehicle_status"]
    assert validation["limit"] == 9
    assert f"read_parquet('{VEHICLE_URL}')" in validation["direct_sql"]
    assert "LOAD httpfs;" in validation["direct_sql"]
    assert f"FROM {table['ref']}" in validation["odd_sql"]
    assert "read_parquet" not in validation["odd_sql"]
    assert "ATTACH ':memory:' AS odd (TYPE open_data_duck);" in validation["odd_sql"]
    for sql_field in ("direct_sql", "odd_sql"):
        assert "sum(number_of_vehicles) AS vehicles" in validation[sql_field]
        assert "WHERE model_year >= DATE '2023-01-01'" in validation[sql_field]
        assert "GROUP BY model_year, vehicle_status" in validation[sql_field]
        assert "ORDER BY model_year DESC, vehicle_status" in validation[sql_field]
        assert "LIMIT 9" in validation[sql_field]
    # Only the English columns are compared, so the pair does not depend on the Arabic aliases.
    for alias in VEHICLE_ARABIC_ALIASES.values():
        assert alias not in validation["direct_sql"]
        assert alias not in validation["odd_sql"]


def test_moi_qa_traffic_warns_about_cells_nulls_partial_year_and_slow_export() -> None:
    accidents = _table("traffic_accidents")
    accident_warnings = "\n".join(accidents["warnings"])
    assert "sum(total)" in accident_warnings
    assert "count(*) counts cells" in accident_warnings
    assert "NULL on about 22%" in accident_warnings
    assert "NOT AN TRAFFIC ACCIDENT" in accident_warnings
    assert "2025 covers only part of the year" in accident_warnings
    assert "about 70 s" in accident_warnings
    assert ACCIDENT_2024_URL in accident_warnings
    assert "pin results by access date" in accident_warnings
    assert "Opendatasoft" in accident_warnings
    assert any(item.startswith("accident year") for item in accidents["ask_for"])

    vehicles = _table("registered_vehicles")
    vehicle_warnings = "\n".join(vehicles["warnings"])
    assert "sum(number_of_vehicles)" in vehicle_warnings
    assert "vehicle_status = 'Active'" in vehicle_warnings
    assert "929,286" in vehicle_warnings
    assert "about 25 s" in vehicle_warnings
    assert "pin results by access date" in vehicle_warnings
    assert any(item.startswith("vehicle_status") for item in vehicles["ask_for"])
