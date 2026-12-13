from __future__ import annotations

import re
from pathlib import Path

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "worldbank.wgi.governance-estimates"
TABLE_REF = "odd.worldbank_wgi.latest.governance_estimates"
FACADE_URL = (
    "https://api.worldbank.org/v2/country/DEU%3BKEN%3BUSA/indicator/"
    "GOV_WGI_VA.EST%3BGOV_WGI_PV.EST%3BGOV_WGI_GE.EST%3BGOV_WGI_RQ.EST%3BGOV_WGI_RL.EST%3BGOV_WGI_CC.EST"
    "?source=3&format=json&date=2022:2023&per_page=1000"
)
DIRECT_URL = (
    "https://api.worldbank.org/v2/country/USA;DEU;KEN/indicator/GOV_WGI_GE.EST"
    "?source=3&format=json&date=2022:2023&per_page=100"
)
FACADE_COLUMNS = [
    "country_code",
    "country_name",
    "indicator_id",
    "indicator_name",
    "year",
    "value",
    "obs_status",
    "decimal_places",
]
VALIDATION_COLUMNS = "country_code, country_name, indicator_id, year, value"
# Mirrors the native source-controlled SQL validator token blocklist.
BLOCKED_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete", "copy",
    "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
    "getvariable", "current_setting", "duckdb_settings", "duckdb_secrets",
}  # fmt: skip


def _load_source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def test_worldbank_wgi_uses_bounded_api_facade() -> None:
    source = _load_source()
    table = source["tables"][0]
    validation = table["validations"][0]
    discover_sql = source["discovery"]["discover_sql"]
    metadata = "\n".join(
        [
            source["name"],
            source["authority"],
            source["attribution"],
            table["description"],
            "\n".join(table.get("ask_for", [])),
            "\n".join(table.get("warnings", [])),
        ]
    ).casefold()

    assert source["status"] == "candidate"
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert "0038026" in source["license_url"]
    assert "cc by 4.0" in source["attribution"].casefold()
    assert source["discovery"]["namespace"] == "odd.worldbank_wgi.latest"
    assert "'sql' AS reader" in discover_sql
    assert f"read_json_auto(''{FACADE_URL}'')" in discover_sql
    assert "WHERE json_type(json) = ''ARRAY''" in discover_sql
    assert table["id"] == "governance_estimates"
    assert table["ref"] == TABLE_REF
    assert list(table["columns_hint"]) == FACADE_COLUMNS
    assert validation["id"] == TABLE_REF
    assert validation["compare"] == "exact"
    assert validation["order_by"] == ["country_code", "year"]
    assert validation["limit"] == 10
    assert f"read_json_auto('{DIRECT_URL}')" in validation["direct_sql"]
    assert validation["direct_sql"].lstrip().startswith("INSTALL httpfs;\nLOAD httpfs;")
    assert f"FROM {TABLE_REF}" in validation["odd_sql"]
    assert "read_json" not in validation["odd_sql"]
    assert "GOV_WGI_GE.EST" in validation["odd_sql"]
    for sql in (validation["direct_sql"], validation["odd_sql"]):
        assert "ORDER BY country_code, year" in sql
        assert "LIMIT 10" in sql
    assert VALIDATION_COLUMNS in validation["odd_sql"]
    for fragment in [
        "perception-based",
        "confidence",
        "0-100 score",
        "per_page",
        "biennial",
        "kaufmann",
        "iso3",
    ]:
        assert fragment in metadata


def test_worldbank_wgi_discover_sql_is_validator_safe() -> None:
    source = _load_source()
    discover_sql = source["discovery"]["discover_sql"]
    assert discover_sql.rstrip().count(";") <= 1
    nested_path = discover_sql[discover_sql.index("'SELECT r->>") : discover_sql.index("' AS path")]
    assert ";" not in nested_path
    assert nested_path.count("read_json_auto(''") == 1
    tokens = set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower()))
    assert not tokens & BLOCKED_TOKENS
