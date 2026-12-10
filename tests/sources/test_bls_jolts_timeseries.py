from __future__ import annotations

from pathlib import Path

from odd.registry import load_registry

REGISTRY_PATH = Path("registry/sources.yml")


def test_bls_jolts_timeseries_declares_flattened_api_facade_metadata() -> None:
    registry = load_registry(REGISTRY_PATH)
    source = next(source for source in registry["sources"] if source["id"] == "bls.jolts-timeseries")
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
    assert source["authority"].startswith("U.S. Bureau of Labor Statistics")
    assert source["license_url"] == "https://www.bls.gov/bls/linksite.htm"
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["release"]["latest"] == {
        "method": "static-api-smoke",
        "url": "https://api.bls.gov/publicAPI/v2/timeseries/data/JTU000000000000000JOL?startyear=2024&endyear=2024",
    }
    assert source["discovery"]["namespace"] == "odd.bls_jolts_timeseries.latest"
    assert "'sql' AS reader" in source["discovery"]["discover_sql"]
    assert table["id"] == "series_observations"
    assert table["ref"] == "odd.bls_jolts_timeseries.latest.series_observations"
    assert validation["id"] == table["ref"]
    assert "read_text('https://api.bls.gov/publicAPI/v2/timeseries/data/JTU000000000000000JOL" in validation["direct_sql"]
    assert f"FROM {table['ref']}" in validation["odd_sql"]
    assert "jtu000000000000000jol" in metadata
    assert "job_openings_thousands" in metadata
    assert "results.series[0].data" in metadata
    assert "parameterized JOLTS series IDs".casefold() in metadata
