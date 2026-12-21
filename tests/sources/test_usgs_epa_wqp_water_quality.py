from __future__ import annotations

import re
from pathlib import Path

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "usgs-epa.wqp.water-quality"
NAMESPACE = "odd.wqp.latest"
STATION_URL = "https://waterqualitydata.epa.gov/data/Station/search?statecode=US%3A11&mimeType=csv&zip=no"
RESULT_URL = (
    "https://waterqualitydata.epa.gov/data/Result/search?statecode=US%3A11&characteristicName=pH"
    "&startDateLo=01-01-2023&startDateHi=01-31-2023&mimeType=csv&zip=no"
)
BLOCKED_SOURCE_SQL_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
}


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _table(table_id: str) -> dict:
    return next(table for table in _source()["tables"] if table["id"] == table_id)


def test_wqp_is_a_public_federal_latest_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["license_url"] == "https://edg.epa.gov/EPA_Data_License.html"
    assert "10.5066/P9QRKUVJ" in source["attribution"]
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["discovery"]["namespace"] == NAMESPACE
    assert [table["id"] for table in source["tables"]] == ["stations", "results"]


def test_wqp_discovery_pins_bounded_dc_queries() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]

    assert f"read_csv(''{STATION_URL}'')" in discover_sql
    assert f"read_csv(''{RESULT_URL}'', all_varchar = true)" in discover_sql
    assert discover_sql.count("'sql' AS reader") == 2
    assert discover_sql.count(";") == 1
    # Every WQP query must stay bounded; an unfiltered national search is millions of rows.
    # www.waterqualitydata.us serves an *.epa.gov certificate that fails TLS verification.
    assert "waterqualitydata.us" not in discover_sql
    urls = re.findall(r"https://waterqualitydata\.epa\.gov/data/\w+/search\?[^']+", discover_sql)
    assert len(urls) == 2
    for url in urls:
        assert "statecode=US%3A11" in url

    # The native source-SQL validator tokenizes on non-alphanumerics, ignoring string literals.
    tokens = set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower()))
    assert not tokens & BLOCKED_SOURCE_SQL_TOKENS


def test_wqp_validation_pairs_match_table_refs() -> None:
    for table_id, url in [("stations", STATION_URL), ("results", RESULT_URL)]:
        table = _table(table_id)
        validation = table["validations"][0]

        assert table["ref"] == f"{NAMESPACE}.{table_id}"
        assert validation["id"] == table["ref"]
        assert validation["release"] == "latest"
        assert validation["compare"] == "exact"
        assert validation["limit"] == 5
        assert url in validation["direct_sql"]
        assert f"FROM {table['ref']}" in validation["odd_sql"]
        assert "read_csv" not in validation["odd_sql"]
        for sql_field in ("direct_sql", "odd_sql"):
            assert "ORDER BY MonitoringLocationIdentifier" in validation[sql_field]
            assert "LIMIT 5" in validation[sql_field]

    assert "all_varchar = true" in _table("results")["validations"][0]["direct_sql"]


def test_wqp_warnings_mark_fixed_smoke_facades() -> None:
    for table_id in ("stations", "results"):
        table = _table(table_id)
        warnings = "\n".join(table["warnings"]).casefold()
        assert "fixed smoke facade" in warnings
        assert "double-quoted" in warnings
        assert table["ask_for"]

    assert "TRY_CAST(ResultMeasureValue AS DOUBLE)" in "\n".join(_table("results")["warnings"])
