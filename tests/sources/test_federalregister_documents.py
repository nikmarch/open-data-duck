from __future__ import annotations

from pathlib import Path

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")


def test_federalregister_documents_declares_bounded_flattened_api_facade() -> None:
    registry = load_registry(REGISTRY_PATH)
    source = next(source for source in registry["sources"] if source["id"] == "federalregister.documents")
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
    assert (
        source["authority"]
        == "Office of the Federal Register, National Archives and Records Administration, and U.S. Government Publishing Office"
    )
    assert source["license_url"] == (
        "https://www.federalregister.gov/reader-aids/government-policy-and-ofr-procedures/"
        "about-this-site#copyright"
    )
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["release"]["latest"] == {
        "method": "static-federalregister-api-sample",
        "url": "https://www.federalregister.gov/api/v1/documents.json",
    }
    assert source["discovery"]["namespace"] == "odd.federalregister.latest"
    assert "'sql' AS reader" in source["discovery"]["discover_sql"]
    assert "read_json_auto(''https://www.federalregister.gov/api/v1/documents.json" in source[
        "discovery"
    ]["discover_sql"]
    assert "unnest(results)" in source["discovery"]["discover_sql"]
    assert "array_to_string(document.agency_names" in source["discovery"]["discover_sql"]
    assert "chr(59) || '' ''" in source["discovery"]["discover_sql"]

    assert table["id"] == "documents"
    assert table["ref"] == "odd.federalregister.latest.documents"
    assert any("date range" in item for item in table["ask_for"])
    assert any("govinfo" in item for item in table["ask_for"])
    assert table["columns_hint"]["document_number"].startswith("Federal Register document number")
    assert validation["id"] == table["ref"]
    assert "read_json_auto('https://www.federalregister.gov/api/v1/documents.json" in validation[
        "direct_sql"
    ]
    assert "FROM odd.federalregister.latest.documents" in validation["odd_sql"]
    assert "array_to_string(document.agency_names" in validation["direct_sql"]

    for fragment in [
        "federal register documents",
        "office of the federal register",
        "national archives",
        "government publishing office",
        "published documents endpoint",
        "official legal reliance",
        "govinfo.gov",
        "small fixed latest-documents validation sample",
        "parameterized table arguments",
    ]:
        assert fragment in metadata
