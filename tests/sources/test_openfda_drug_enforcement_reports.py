from __future__ import annotations

from pathlib import Path

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")


def test_openfda_drug_enforcement_reports_declares_bounded_flattened_api_facade() -> None:
    registry = load_registry(REGISTRY_PATH)
    source = next(
        source for source in registry["sources"] if source["id"] == "openfda.drug.enforcement-reports"
    )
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
    assert source["license_url"] == "https://open.fda.gov/license/"
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["release"]["latest"] == {
        "method": "static-openfda-api-sample",
        "url": "https://api.fda.gov/drug/enforcement.json",
    }
    assert source["discovery"]["namespace"] == "odd.openfda_drug_enforcement_reports.latest"
    assert "'sql' AS reader" in source["discovery"]["discover_sql"]
    assert "read_json_auto(''https://api.fda.gov/drug/enforcement.json" in source["discovery"][
        "discover_sql"
    ]
    assert "unnest(results)" in source["discovery"]["discover_sql"]
    assert table["id"] == "drug_enforcement_reports"
    assert table["ref"] == "odd.openfda_drug_enforcement_reports.latest.drug_enforcement_reports"
    assert any("classification" in item for item in table["ask_for"])
    assert any("product" in item for item in table["ask_for"])
    assert table["columns_hint"]["recalling_firm"] == "Firm responsible for the recall."
    assert validation["id"] == table["ref"]
    assert "read_json_auto('https://api.fda.gov/drug/enforcement.json" in validation["direct_sql"]
    assert "FROM odd.openfda_drug_enforcement_reports.latest.drug_enforcement_reports" in validation[
        "odd_sql"
    ]
    assert "unnest(results)" in validation["direct_sql"]
    for fragment in [
        "drug enforcement recall reports",
        "small fixed smoke sample",
        "broader openfda queries",
        "recalling_firm",
        "reason_for_recall",
        "report_date",
    ]:
        assert fragment in metadata
