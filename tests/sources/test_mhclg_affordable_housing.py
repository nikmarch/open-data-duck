from __future__ import annotations

import json
import re
from pathlib import Path

import duckdb
import pytest

from odd.registry import load_registry
from odd.source_coverage import classify_source, load_plan
from odd.source_sql_policy import check_source_sql

SOURCE_ID = "mhclg.affordable-housing"
NAMESPACE = "odd.mhclg_affordable_housing.latest"
PAGE_URL = "https://www.gov.uk/api/content/government/statistical-data-sets/live-tables-on-affordable-housing-supply"
CSV_URL = "https://example.test/media/abc123/AHS_199192_to_202526_open_data.csv"
# Attachment titles as GOV.UK prints them, with the siblings that must not match.
ATTACHMENTS = {
    "Table 1011: additional affordable housing supply, detailed breakdown by local authority": "https://example.test/Live_Table_1011.xlsx",
    "Affordable housing supply open data": CSV_URL,
    "Affordable housing supply data dictionary": "https://example.test/Data_dictionary.docx",
}
HEADER = (
    "LA_code,LA_name,County_code,County_name,Metropolitan_county_code,Metropolitan_county_name,Region_code,Region_name,"
    "MSA_code,MSA_name,Rural_urban,Year,Tenure,Completions,s106,Type,Provider,Funding_stream,LAD25CD,LAD25NM,Units\n"
)
SELBY = (
    "E07000169,Selby,E10000023,North Yorkshire,[z],[z],E12000003,Yorkshire and The Humber,E47000012,York and North Yorkshire,"
    "Rural,2006-07,Affordable Home Ownership,Completion,Y,NB,U,s106 nil grant,E06000065,North Yorkshire,4\n"
)
UNKNOWN = "[x],LA Unknown,[z],[z],[z],[z],[x],[x],[x],[x],[x],2005-06,Social Rent,Completion,N,NB,PRP,Other Grant/Public Funding,[x],[x],1200\n"


def _source() -> dict:
    registry = load_registry(Path("registry/sources.yml"))
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _table() -> dict:
    [table] = _source()["tables"]
    return table


def _path(tmp_path: Path) -> str:
    fixture = tmp_path / "page.json"
    attachments = [{"title": title, "url": url} for title, url in ATTACHMENTS.items()]
    fixture.write_text(json.dumps({"details": {"attachments": attachments}}), encoding="utf-8")
    sql = _source()["discovery"]["discover_sql"]
    assert sql.count(PAGE_URL) == 1
    [(name, reader, path)] = duckdb.connect().execute(sql.replace(PAGE_URL, str(fixture))).fetchall()
    assert (name, reader) == ("supply", "sql")
    return path


def _read(tmp_path: Path, *rows: str) -> list[dict]:
    """Run the facade SQL on a local copy of the CSV."""
    csv = tmp_path / "supply.csv"
    csv.write_text(HEADER + "".join(rows), encoding="utf-8")
    path = _path(tmp_path)
    assert path.count(CSV_URL) == 1
    result = duckdb.connect().execute(path.replace(CSV_URL, str(csv)))
    columns = [column[0] for column in result.description]
    assert columns == list(_table()["columns_hint"])
    return [dict(zip(columns, row, strict=True)) for row in result.fetchall()]


def test_source_metadata() -> None:
    source = _source()
    assert source["status"] == "candidate"
    assert source["categories"] == ["property-housing"]
    assert [area["code"] for area in source["geography"]] == ["GB-ENG"]
    assert "Open Government Licence v3.0" in source["attribution"]
    assert "Changes:" in source["attribution"]
    assert "open-government-licence/version/3" in source["license_url"]
    assert source["discovery"]["namespace"] == NAMESPACE
    assert classify_source(SOURCE_ID, source["categories"], load_plan().classify) == ("property-housing", "developed-national")


def test_validation_pair_uses_the_facade() -> None:
    table = _table()
    [validation] = table["validations"]
    assert table["ref"] == validation["id"] == f"{NAMESPACE}.supply"
    assert validation["compare"] == "exact"
    assert validation["source_release_floats"] is True
    # The CSV address changes every release, so the control looks it up too.
    assert PAGE_URL in validation["direct_sql"]
    assert f"FROM {table['ref']}" in validation["odd_sql"]
    assert "read_csv" not in validation["odd_sql"]


def test_source_sql_is_allowed(tmp_path: Path) -> None:
    check_source_sql(SOURCE_ID, _source()["discovery"]["discover_sql"])
    check_source_sql(SOURCE_ID, _path(tmp_path))


def test_facade_keeps_the_old_and_the_current_council(tmp_path: Path) -> None:
    [row] = _read(tmp_path, SELBY)
    assert row == {
        "year": "2006-07",
        "stage": "Completion",
        "tenure": "Affordable Home Ownership",
        "units": 4,
        "local_authority_code": "E07000169",
        "local_authority": "Selby",
        "current_local_authority_code": "E06000065",
        "current_local_authority": "North Yorkshire",
        "county_code": "E10000023",
        "county": "North Yorkshire",
        "metropolitan_county_code": None,
        "metropolitan_county": None,
        "region_code": "E12000003",
        "region": "Yorkshire and The Humber",
        "combined_authority_code": "E47000012",
        "combined_authority": "York and North Yorkshire",
        "rural_urban": "Rural",
        "s106": "Y",
        "type": "NB",
        "provider": "U",
        "funding_stream": "s106 nil grant",
    }


def test_markers_become_null_and_repeated_rows_stay(tmp_path: Path) -> None:
    rows = _read(tmp_path, UNKNOWN, UNKNOWN)
    assert len(rows) == 2
    assert {key for key, value in rows[0].items() if value is not None} == {
        "year", "stage", "tenure", "units", "local_authority", "s106", "type", "provider", "funding_stream",
    }  # fmt: skip


def test_text_in_units_fails_instead_of_becoming_null(tmp_path: Path) -> None:
    with pytest.raises(duckdb.ConversionException):
        _read(tmp_path, SELBY.replace(",4\n", ",[x]\n"))


def test_warnings_cover_pitfalls() -> None:
    warnings = " ".join(_table()["warnings"])
    for part in (
        "Always filter stage",
        "Always use sum(units)",
        "wider than social rent",
        "Starts begin in 2015-16",
        "starts have tenure 'Unknown'",
        "Shared ownership is not comparable over time",
        "bought or refurbished",
        "A missing combination means no homes",
        "Use current_local_authority_code",
    ):
        assert part in warnings


def test_row_estimate_shape() -> None:
    table = _table()
    assert table["rows_estimate"] > 0
    assert re.fullmatch(r"\d{4}-\d{2}-\d{2}", table["rows_as_of"])
