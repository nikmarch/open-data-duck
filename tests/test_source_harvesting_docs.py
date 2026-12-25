from pathlib import Path


README = Path("README.md")
SOURCE_HARVESTING = Path("docs/source-harvesting.md")


def test_readme_leads_with_query_by_name() -> None:
    readme = README.read_text(encoding="utf-8")

    opening = readme.split("## Quick start", 1)[0]
    assert "**Query public data by name, in DuckDB.**" in opening
    assert "FROM odd.census_popest.v2025.county_totals" in opening
    assert "facade" not in opening
    assert "docs/source-harvesting.md" in readme


def test_source_harvesting_doc_captures_candidate_feeder_strategy() -> None:
    doc = SOURCE_HARVESTING.read_text(encoding="utf-8")

    assert "Do not ingest millions of catalog records directly" in doc
    assert "AWS Open Data feeder" in doc
    assert "Socrata feeder" in doc
    assert "CKAN / DCAT feeder" in doc
    assert "STAC feeder" in doc
    assert "Promotion gate" in doc
    assert "direct_sql" in doc
    assert "odd_sql" in doc
