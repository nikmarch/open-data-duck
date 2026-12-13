from __future__ import annotations

import json
import re
from pathlib import Path

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "fta.ntd.monthly-ridership"
NAMESPACE = "odd.fta_ntd.latest"
TABLE_REF = f"{NAMESPACE}.monthly_ridership"
SELECTED_COLUMNS = [
    "ntd_id",
    "legacy_ntd_id",
    "agency",
    "mode_type_of_service_status",
    "reporter_type",
    "uace_cd",
    "uza_name",
    "mode",
    "tos",
    "_3_mode",
    "date",
    "upt",
    "vrm",
    "vrh",
    "voms",
    "agency_mode_tos_date",
    "state",
    "fta_region",
]
SAMPLE_URL = (
    "https://data.transportation.gov/resource/8bui-9xvu.csv"
    f"?$select={','.join(SELECTED_COLUMNS)}"
    "&$where=date=%272025-06-01T00:00:00.000%27"
    "&$order=ntd_id,mode,tos&$limit=50000"
)
BLOCKED_SQL_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
}


def _load_source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def test_fta_ntd_monthly_ridership_declares_bounded_soda_facade() -> None:
    source = _load_source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "socrata"
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["license_url"] == "https://www.usa.gov/government-works"
    assert "Federal Transit Administration" in source["attribution"]
    assert "8bui-9xvu" in source["attribution"]
    assert source["release"]["latest"] == {
        "method": "static-soda-export",
        "url": "https://data.transportation.gov/resource/8bui-9xvu.csv",
    }
    assert source["discovery"]["namespace"] == NAMESPACE
    discover_sql = source["discovery"]["discover_sql"]
    assert "'monthly_ridership' AS name" in discover_sql
    assert "'read_csv_auto' AS reader" in discover_sql
    assert f"'{SAMPLE_URL}' AS path" in discover_sql
    assert discover_sql.count(";") == 1
    assert len(source["tables"]) == 1
    assert source["tables"][0]["ref"] == TABLE_REF


def test_fta_ntd_monthly_ridership_validation_pair_matches_issue() -> None:
    table = _load_source()["tables"][0]
    validation = table["validations"][0]

    assert validation["id"] == TABLE_REF
    assert validation["release"] == "latest"
    assert validation["compare"] == "exact"
    assert validation["order_by"] == ["mode", "tos"]
    assert validation["limit"] == 10
    assert f"read_csv_auto('{SAMPLE_URL}', header = true, all_varchar = true)" in validation["direct_sql"]
    assert f"FROM {TABLE_REF}" in validation["odd_sql"]
    assert "httpfs" not in validation["odd_sql"]
    for sql in (validation["direct_sql"], validation["odd_sql"]):
        assert "SELECT ntd_id, agency, mode, tos, date, upt, vrm, vrh, voms" in sql
        assert "WHERE ntd_id = '20008' AND date = '2025-06-01T00:00:00.000'" in sql
        assert "ORDER BY mode, tos" in sql
        assert "LIMIT 10" in sql


def test_fta_ntd_monthly_ridership_columns_hint_cover_selected_columns() -> None:
    columns_hint = _load_source()["tables"][0]["columns_hint"]
    assert list(columns_hint) == SELECTED_COLUMNS
    assert all(isinstance(value, str) and value for value in columns_hint.values())


def test_fta_ntd_monthly_ridership_reader_options_keep_ntd_id_as_text() -> None:
    discover_sql = _load_source()["discovery"]["discover_sql"]
    start = discover_sql.index("'{") + 1
    end = discover_sql.index("}'", start) + 1
    assert json.loads(discover_sql[start:end]) == {"header": True, "all_varchar": True}


def test_fta_ntd_monthly_ridership_discover_sql_avoids_native_blocked_tokens() -> None:
    discover_sql = _load_source()["discovery"]["discover_sql"]
    tokens = set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower()))
    assert not tokens & BLOCKED_SQL_TOKENS


def test_fta_ntd_monthly_ridership_warnings_cover_sample_and_caveats() -> None:
    table = _load_source()["tables"][0]
    for item in [*table["ask_for"], *table["warnings"]]:
        assert isinstance(item, str)
        assert len(item) > 20
    warnings = "\n".join(table["warnings"]).casefold()
    assert "leading zeros" in warnings
    assert "all_varchar" in warnings
    assert "estimates" in warnings
    assert "$offset" in warnings
    assert "smoke sample" in warnings and "row_count=1308" in warnings
