from __future__ import annotations

from pathlib import Path

from odd.registry import load_registry

REGISTRY_PATH = Path("registry/sources.yml")


def _source(source_id: str) -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == source_id)


def test_bls_series_declares_parameterized_facade() -> None:
    source = _source("bls.series")
    table = source["tables"][0]
    validation = table["validations"][0]
    warnings = "\n".join(table["warnings"]).casefold()

    assert source["status"] == "candidate"
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["auth"]["required"] is False
    assert source["auth"]["duckdb_setting"] == "odd_bls_api_key"
    assert source["auth"]["query_parameter"] == "registrationkey"
    assert source["discovery"]["namespace"] == "odd.bls.latest"
    assert "'open_data_bls_series' AS reader" in source["discovery"]["discover_sql"]
    assert "registrationkey={api_key}" in source["discovery"]["discover_sql"]
    assert table["ref"] == "odd.bls.latest.series"
    assert set(table["columns_hint"]) == {
        "series_id",
        "year",
        "period",
        "period_name",
        "value",
        "footnotes",
        "latest",
    }
    assert "where series_id" in "\n".join(table["ask_for"]).casefold()
    assert "25 queries per day" in warnings
    assert "10 years per query" in warnings
    assert validation["id"] == table["ref"]
    assert "WHERE series_id = 'LNS14000000' AND year = 2024" in validation["odd_sql"]
    assert "LNS14000000?startyear=2024&endyear=2024" in validation["direct_sql"]


def test_fred_series_parameterized_table_sits_beside_gdp_sample() -> None:
    source = _source("fred.series-observations")
    tables = {table["id"]: table for table in source["tables"]}

    assert set(tables) == {"series_observations", "series"}
    assert source["auth"]["required"] is True
    assert "'open_data_fred_series' AS reader" in source["discovery"]["discover_sql"]
    assert "'read_json' AS reader" in source["discovery"]["discover_sql"]
    assert "series_id=" not in source["discovery"]["discover_sql"].split("UNION ALL")[1]

    series = tables["series"]
    validation = series["validations"][0]
    assert series["ref"] == "odd.fred.latest.series"
    assert set(series["columns_hint"]) == {"series_id", "date", "value", "realtime_start", "realtime_end"}
    assert "at most 10 ids" in "\n".join(series["ask_for"])
    assert validation["id"] == series["ref"]
    assert "WHERE series_id = 'UNRATE' AND date BETWEEN" in validation["odd_sql"]
    assert "series_id=UNRATE" in validation["direct_sql"]
    assert "observation_start=2024-01-01" in validation["direct_sql"]
