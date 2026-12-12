from __future__ import annotations

from pathlib import Path

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")


def test_crossref_works_declares_bounded_flattened_api_facade() -> None:
    registry = load_registry(REGISTRY_PATH)
    source = next(source for source in registry["sources"] if source["id"] == "crossref.works")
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
    assert source["authority"].startswith("Crossref")
    assert source["license_url"] == (
        "https://www.crossref.org/documentation/retrieve-metadata/rest-api/"
        "rest-api-metadata-license-information/"
    )
    assert "mailto=" in source["attribution"]
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["release"]["latest"] == {
        "method": "static-crossref-api-sample",
        "url": "https://api.crossref.org/works",
    }
    assert source["discovery"]["namespace"] == "odd.crossref.latest"
    assert "'sql' AS reader" in source["discovery"]["discover_sql"]
    assert "read_json_auto(''https://api.crossref.org/works?filter=" in source["discovery"]["discover_sql"]
    assert "unnest(message.items)" in source["discovery"]["discover_sql"]
    assert "mailto=open-data-duck@users.noreply.github.com" in source["discovery"]["discover_sql"]
    assert ";" not in source["discovery"]["discover_sql"].rstrip().rstrip(";")

    assert table["id"] == "works"
    assert table["ref"] == "odd.crossref.latest.works"
    assert all(isinstance(item, str) for item in table["warnings"])
    assert any("from-pub-date" in item for item in table["ask_for"])
    assert any("rows per page" in item for item in table["ask_for"])
    assert table["columns_hint"]["doi"].startswith("Digital Object Identifier")
    assert validation["id"] == table["ref"]
    assert validation["compare"] == "exact"
    assert validation["order_by"] == ["doi"]
    assert validation["limit"] == 5
    assert "read_json_auto('https://api.crossref.org/works?filter=" in validation["direct_sql"]
    assert "rows=100" in validation["direct_sql"]
    assert "type:journal-article" in validation["direct_sql"]
    assert "issn:0168-0072" in validation["direct_sql"]
    assert "issn:0168-0072" in source["discovery"]["discover_sql"]
    assert 'i."is-referenced-by-count" AS is_referenced_by_count' in validation["direct_sql"]
    assert "FROM odd.crossref.latest.works" in validation["odd_sql"]
    assert "ORDER BY doi" in validation["odd_sql"]

    for fragment in [
        "crossref",
        "doi registration agency",
        "polite",
        "mailto=",
        "190 million",
        "filter= and rows=",
        "fixed bounded smoke sample",
        "parameterized api table arguments",
        "double-quoted",
        "license[]",
        "bibliographic fields only",
    ]:
        assert fragment in metadata
