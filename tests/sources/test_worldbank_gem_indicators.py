from __future__ import annotations

import re
from pathlib import Path

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "worldbank.gem.indicators"
TABLE_REF = "odd.worldbank_gem.latest.cpi_inflation_monthly"
FACADE_URL = (
    "https://api.worldbank.org/v2/country/all/indicator/CPTOTSAXNZGY"
    "?source=15&format=json&date=2025M01:2025M12&per_page=20000"
)
DIRECT_URL = (
    "https://api.worldbank.org/v2/country/USA;BRA;DEU;IND;KEN/indicator/CPTOTSAXNZGY"
    "?source=15&format=json&date=2025M06:2025M06&per_page=100"
)
FACADE_COLUMNS = [
    "country_code",
    "country_name",
    "indicator_id",
    "indicator_name",
    "period",
    "value",
    "obs_status",
    "decimal_places",
]
VALIDATION_COLUMNS = "country_code, country_name, indicator_id, period, round(value, 4) AS value"
# Mirrors the native source-controlled SQL validator token blocklist.
BLOCKED_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete", "copy",
    "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
    "getvariable", "current_setting", "duckdb_settings", "duckdb_secrets",
}  # fmt: skip


def _load_source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def test_worldbank_gem_uses_bounded_api_facade() -> None:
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
            "\n".join(table.get("columns_hint", {}).values()),
        ]
    ).casefold()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert "0037798" in source["license_url"]
    assert "cc by 4.0" in source["attribution"].casefold()
    assert "source 15" in source["attribution"].casefold()
    assert source["release"]["latest"]["url"] == "https://api.worldbank.org/v2/sources/15/indicators?format=json"
    assert source["discovery"]["namespace"] == "odd.worldbank_gem.latest"
    assert "'sql' AS reader" in discover_sql
    assert f"read_text(''{FACADE_URL}'')" in discover_sql
    assert "json_extract(j, ''$[1]'')::JSON[]" in discover_sql
    assert "''$.country.id''" in discover_sql
    assert "countryiso3code" not in discover_sql
    assert len(source["tables"]) == 1
    assert table["id"] == "cpi_inflation_monthly"
    assert table["ref"] == TABLE_REF
    assert list(table["columns_hint"]) == FACADE_COLUMNS
    assert validation["id"] == TABLE_REF
    assert validation["compare"] == "exact"
    assert validation["source_release_floats"] is True
    assert validation["order_by"] == ["country_code"]
    assert validation["limit"] == 5
    assert f"read_text('{DIRECT_URL}')" in validation["direct_sql"]
    assert validation["direct_sql"].lstrip().startswith("INSTALL httpfs;\nLOAD httpfs;")
    assert "json_extract(j, '$[1]')::JSON[]" in validation["direct_sql"]
    assert "'$.country.id'" in validation["direct_sql"]
    assert f"FROM {TABLE_REF}" in validation["odd_sql"]
    assert "read_text" not in validation["odd_sql"]
    assert "period = '2025M06'" in validation["odd_sql"]
    assert "country_code IN ('BRA', 'DEU', 'IND', 'KEN', 'USA')" in validation["odd_sql"]
    assert VALIDATION_COLUMNS in validation["odd_sql"]
    for sql in (validation["direct_sql"], validation["odd_sql"]):
        assert "ORDER BY country_code" in sql
        assert "LIMIT 5" in sql
        assert "round(" in sql
    for fragment in [
        "global economic monitor",
        "source=15",
        "cptotsaxnzgy",
        "country.id",
        "countryiso3code",
        "strptime(period, '%ym%m')",
        "per_page",
        "two-element json envelope",
        "read_text",
        "trailing commas",
        "gemdataextr.zip",
        "rate limits",
        "parameterized",
        "coresa",
        "nygdpmktpsakd",
        "unempsa_",
        "lastupdated 2026-12-09",
    ]:
        assert fragment in metadata


def test_worldbank_gem_discover_sql_is_validator_safe() -> None:
    source = _load_source()
    discover_sql = source["discovery"]["discover_sql"]
    assert discover_sql.rstrip().count(";") <= 1
    nested_path = discover_sql[discover_sql.index("'WITH raw AS") : discover_sql.index("' AS path")]
    assert ";" not in nested_path
    assert nested_path.count("read_text(''") == 1
    tokens = set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower()))
    assert not tokens & BLOCKED_TOKENS
