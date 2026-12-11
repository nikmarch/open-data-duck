from __future__ import annotations

from pathlib import Path

from odd.registry import load_registry

REGISTRY_PATH = Path("registry/sources.yml")


def test_bls_laus_series_observations_declares_flattened_api_smoke_facade() -> None:
    registry = load_registry(REGISTRY_PATH)
    source = next(source for source in registry["sources"] if source["id"] == "bls.laus-series-observations")
    table = source["tables"][0]
    validation = table["validations"][0]
    metadata = "\n".join(
        [
            source["name"],
            source["authority"],
            source["attribution"],
            table["description"],
            "\n".join(table.get("ask_for", [])),
            "\n".join(table.get("warnings", [])),
            "\n".join(table.get("columns_hint", {}).values()),
            validation["direct_sql"],
            validation["odd_sql"],
            source["discovery"]["discover_sql"],
        ]
    ).casefold()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["authority"] == "U.S. Bureau of Labor Statistics Local Area Unemployment Statistics"
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["discovery"]["namespace"] == "odd.bls_laus.latest"
    assert "'sql' AS reader" in source["discovery"]["discover_sql"]
    assert table["id"] == "series_observations"
    assert table["ref"] == "odd.bls_laus.latest.series_observations"
    assert validation["id"] == table["ref"]
    assert "read_text('https://api.bls.gov/publicAPI/v2/timeseries/data/LASST020000000000003" in validation[
        "direct_sql"
    ]
    assert f"FROM {table['ref']}" in validation["odd_sql"]
    assert sorted(table["columns_hint"]) == [
        "period",
        "period_name",
        "series_id",
        "unemployment_rate",
        "year",
    ]
    for fragment in [
        "local area unemployment statistics",
        "LASST020000000000003".casefold(),
        "alaska statewide unemployment-rate",
        "unemployment_rate",
        "fixed validation sample",
        "parameterized laus series ids",
    ]:
        assert fragment in metadata
