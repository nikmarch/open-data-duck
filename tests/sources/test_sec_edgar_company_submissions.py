from __future__ import annotations

from pathlib import Path

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")


def test_sec_edgar_company_submissions_declares_bounded_flattened_facade() -> None:
    registry = load_registry(REGISTRY_PATH)
    source = next(source for source in registry["sources"] if source["id"] == "sec.edgar.company-submissions")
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
    assert source["authority"].startswith("U.S. Securities and Exchange Commission")
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["release"]["latest"] == {
        "method": "static-sec-submissions-recent-filings-sample",
        "url": "https://data.sec.gov/submissions/CIK0000320193.json",
    }
    assert source["discovery"]["namespace"] == "odd.sec_edgar_company_submissions.latest"
    assert "'sql' AS reader" in source["discovery"]["discover_sql"]
    assert "filings.recent" in source["discovery"]["discover_sql"]
    assert table["id"] == "company_submissions"
    assert table["ref"] == "odd.sec_edgar_company_submissions.latest.company_submissions"
    assert validation["id"] == table["ref"]
    assert "read_json_auto('https://data.sec.gov/submissions/CIK0000320193.json')" in validation[
        "direct_sql"
    ]
    assert f"FROM {table['ref']}" in validation["odd_sql"]
    for fragment in [
        "accession_number",
        "apple cik",
        "recent-filings smoke sample",
        "sec fair-access guidance",
        "filings.files",
    ]:
        assert fragment in metadata
