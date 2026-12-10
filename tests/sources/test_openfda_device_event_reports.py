from __future__ import annotations

from pathlib import Path

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")


def test_openfda_device_event_reports_declares_bounded_flattened_facade() -> None:
    registry = load_registry(REGISTRY_PATH)
    source = next(source for source in registry["sources"] if source["id"] == "openfda.device-event-reports")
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
    assert source["authority"] == "U.S. Food and Drug Administration openFDA"
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["release"]["latest"] == {
        "method": "static-openfda-api-sample",
        "url": "https://api.fda.gov/device/event.json",
    }
    assert source["discovery"]["namespace"] == "odd.openfda_device_event_reports.latest"
    assert "'sql' AS reader" in source["discovery"]["discover_sql"]
    assert "unnest(results) AS report" in source["discovery"]["discover_sql"]
    assert table["id"] == "device_event_reports"
    assert table["ref"] == "odd.openfda_device_event_reports.latest.device_event_reports"
    assert validation["id"] == table["ref"]
    assert "read_json_auto('https://api.fda.gov/device/event.json?sort=date_received:asc&limit=5')" in validation[
        "direct_sql"
    ]
    assert f"FROM {table['ref']}" in validation["odd_sql"]

    for fragment in [
        "medical device adverse event report",
        "date window",
        "keyless access can be rate-limited",
        "nested arrays",
        "first-device fields only",
        "device_product_code",
        "openfda_device_name",
    ]:
        assert fragment in metadata
