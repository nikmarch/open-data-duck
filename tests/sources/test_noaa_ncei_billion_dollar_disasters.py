from __future__ import annotations

import json
import re
from pathlib import Path

import duckdb
import yaml

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "noaa.ncei.billion-dollar-disasters"
NAMESPACE = "odd.noaa_billions.latest"
CSV_URL = "https://www.ncei.noaa.gov/access/billions/events-US-1980-2024.csv"
BLOCKED_SOURCE_SQL_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
}


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def test_billion_dollar_disasters_is_a_frozen_public_domain_csv_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert "copyrights-and-credits" in source["license_url"]
    assert "10.25921/stkw-7w73" in source["attribution"]
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["release"]["latest"]["url"] == CSV_URL
    assert source["discovery"]["namespace"] == NAMESPACE
    assert [table["id"] for table in source["tables"]] == ["events"]


def test_billion_dollar_disasters_validation_pair_matches_issue() -> None:
    table = _source()["tables"][0]
    validation = table["validations"][0]

    assert table["ref"] == f"{NAMESPACE}.events"
    assert validation["id"] == table["ref"]
    assert validation["release"] == "latest"
    assert validation["source_release"] == "1980-2024"
    assert validation["compare"] == "exact"
    assert validation["limit"] == 5
    assert f"read_csv('{CSV_URL}', skip = 2, header = true)" in validation["direct_sql"]
    assert f"FROM {table['ref']}" in validation["odd_sql"]
    assert "read_csv" not in validation["odd_sql"]
    for sql_field in ("direct_sql", "odd_sql"):
        assert "\"Disaster\" = 'Tropical Cyclone'" in validation[sql_field]
        assert 'ORDER BY "Begin Date"' in validation[sql_field]
        assert "LIMIT 5" in validation[sql_field]


def test_billion_dollar_disasters_discovery_skips_preamble() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]

    rows = duckdb.connect().execute(discover_sql).fetchall()
    assert len(rows) == 1
    name, reader, path, layer, reader_options = rows[0]
    assert (name, reader, path, layer) == ("events", "read_csv", CSV_URL, None)
    assert json.loads(reader_options) == {"skip": 2, "header": True}

    # The native source-SQL validator tokenizes on non-alphanumerics, ignoring string literals.
    tokens = set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower()))
    assert not tokens & BLOCKED_SOURCE_SQL_TOKENS


def test_billion_dollar_disasters_warnings_cover_units_dates_and_retirement() -> None:
    table = _source()["tables"][0]
    hints = table["columns_hint"]

    for column in ["Name", "Disaster", "Begin Date", "End Date", "CPI-Adjusted Cost", "Unadjusted Cost", "Deaths"]:
        assert column in hints

    warnings = "\n".join(table["warnings"]).casefold()
    assert "millions" in warnings
    assert "yyyymmdd" in warnings
    assert "retired" in warnings
    assert "403 rows" in warnings


def test_billion_dollar_disasters_source_release_stays_a_string() -> None:
    raw = yaml.safe_load(Path(f"registry/sources/{SOURCE_ID}.yml").read_text())
    assert raw["tables"][0]["validations"][0]["source_release"] == "1980-2024"
