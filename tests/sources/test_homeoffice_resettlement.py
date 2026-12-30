from __future__ import annotations

import json
import re
from pathlib import Path

import duckdb
import pytest

from odd.registry import load_registry

SOURCE_ID = "homeoffice.resettlement"
NAMESPACE = "odd.homeoffice_resettlement.latest"
API_URL = (
    "https://www.gov.uk/api/content/government/statistical-data-sets/immigration-system-statistics-data-tables"
)
# Attachment titles as GOV.UK prints them, with near misses that must not match.
ATTACHMENTS = {
    "Resettlement summary tables, year ending September 2026": "summary.ods",
    "Resettlement detailed datasets, year ending September 2026": "scheme.xlsx",
    "Resettlement by local authority detailed datasets, year ending September 2026": "authority.xlsx",
    "Refugee family reunion visa grants detailed datasets, year ending September 2026": "family.xlsx",
}
SHEETS = {
    "resettled_people": ("scheme.xlsx", "Data_Res_D02", "A2:M1048576"),
    "resettled_by_local_authority": ("authority.xlsx", "Data_Res_D01", "A2:H1048576"),
    "family_reunion_visas": ("family.xlsx", "Data_Fam_D01", "A2:G1048576"),
}
PEOPLE_ROW = {
    "Year": "2026",
    "Quarter": "2026 Q3",
    "Nationality": "Syria",
    "Region": "Middle East",
    "Case outcome group": "Grant of Protection",
    "Resettlement Scheme": "UK Resettlement Scheme",
    "Resettlement Scheme Subgroup": "UK Resettlement Scheme",
    "Accommodation Type": "N/A",
    "Community Sponsorship": "N/A",
    "Age": "Under 18",
    "Sex": "Female",
    "Host Country": "Iraq",
    "Persons": "3",
}
AUTHORITY_ROW = {
    "Year": "2014",
    "Quarter": "2014 Q1",
    "UK Region": "Yorkshire and The Humber",
    "LAD Code": "E08000032",
    "Local Authority": "Bradford",
    "Resettlement Scheme": "Vulnerable Persons Resettlement Scheme",
    "Community Sponsorship": "N/A",
    "Persons": "13",
}
FAMILY_ROW = {
    "Year": "2010",
    "Quarter": "2010 Q1",
    "Nationality": "Afghanistan",
    "Region": "Asia Central",
    "Sex": "Female",
    "Age": "18-29",
    "Visas granted": "9",
}
# Words the native source SQL policy rejects, also inside string literals.
BLOCKED_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
}  # fmt: skip


def _source() -> dict:
    registry = load_registry(Path("registry/sources.yml"))
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _tables() -> dict[str, dict]:
    return {table["id"]: table for table in _source()["tables"]}


def _paths(tmp_path: Path) -> dict[str, str]:
    fixture = tmp_path / "content.json"
    attachments = [{"title": title, "url": f"https://example.test/{name}"} for title, name in ATTACHMENTS.items()]
    fixture.write_text(json.dumps({"title": "x", "details": {"attachments": attachments}}), encoding="utf-8")
    sql = _source()["discovery"]["discover_sql"]
    assert sql.count(API_URL) == 1
    rows = duckdb.connect().execute(sql.replace(API_URL, str(fixture))).fetchall()
    assert len(rows) == len(SHEETS)
    assert all(reader == "sql" for _, reader, _ in rows)
    return {name: path for name, _, path in rows}


def _read(table_id: str, tmp_path: Path, upstream: dict[str, str]) -> dict:
    """Run the facade SQL on one upstream row plus an empty sheet row, as text like read_xlsx returns it."""
    connection = duckdb.connect()
    columns = ", ".join(f'"{name}" VARCHAR' for name in upstream)
    connection.execute(f"CREATE TABLE sheet ({columns})")
    marks = ", ".join("?" * len(upstream))
    connection.execute(f"INSERT INTO sheet VALUES ({marks})", list(upstream.values()))
    connection.execute(f"INSERT INTO sheet VALUES ({marks})", [None] * len(upstream))
    sql, count = re.subn(r"read_xlsx\([^)]*\)", "sheet", _paths(tmp_path)[table_id])
    assert count == 1
    result = connection.execute(sql)
    names = [column[0] for column in result.description]
    assert names == list(_tables()[table_id]["columns_hint"])
    [row] = result.fetchall()
    return dict(zip(names, row))


def test_source_metadata() -> None:
    source = _source()
    assert source["status"] == "candidate"
    assert source["categories"] == ["conflict-humanitarian", "demographics"]
    for part in ("Home Office", "Crown copyright", "Open Government Licence v3.0", "Changes:"):
        assert part in source["attribution"]
    assert "open-government-licence/version/3" in source["license_url"]
    assert source["requirements"]["duckdb_extensions"] == ["httpfs", "excel"]
    assert source["discovery"]["namespace"] == NAMESPACE
    assert source["discovery"]["force_download"] is True
    assert list(_tables()) == list(SHEETS)


def test_validation_pairs_use_facades() -> None:
    for table_id, table in _tables().items():
        [validation] = table["validations"]
        assert table["ref"] == validation["id"] == f"{NAMESPACE}.{table_id}"
        assert validation["compare"] == "exact"
        # The file URL changes every quarter, so the control looks it up too.
        assert API_URL in validation["direct_sql"]
        assert f"sheet = '{SHEETS[table_id][1]}'" in validation["direct_sql"]
        assert f"FROM {table['ref']}" in validation["odd_sql"]
        assert "read_xlsx" not in validation["odd_sql"]


def test_discovery_finds_each_workbook_by_title(tmp_path: Path) -> None:
    discover_sql = _source()["discovery"]["discover_sql"]
    assert discover_sql.count(";") == 1
    paths = _paths(tmp_path)
    for sql in (discover_sql, *paths.values()):
        assert not set(re.findall(r"[a-z0-9_]+", sql.lower())) & BLOCKED_TOKENS
        # The native policy refuses this reader option in table SQL.
        assert "stop_at_empty" not in sql
    for table_id, (workbook, sheet, cells) in SHEETS.items():
        assert (
            f"read_xlsx('https://example.test/{workbook}', sheet = '{sheet}', range = '{cells}', "
            "header = true, all_varchar = true)"
        ) in paths[table_id]


@pytest.mark.parametrize(
    ("table_id", "upstream"),
    [
        ("resettled_people", PEOPLE_ROW),
        ("resettled_by_local_authority", AUTHORITY_ROW),
        ("family_reunion_visas", FAMILY_ROW),
    ],
)
def test_rows_keep_their_labels_and_get_integer_years_and_counts(
    tmp_path: Path, table_id: str, upstream: dict[str, str]
) -> None:
    year, *labels, count = upstream.values()
    assert list(_read(table_id, tmp_path, upstream).values()) == [int(year), *labels, int(count)]


def test_missing_area_code_is_null_but_the_name_stays(tmp_path: Path) -> None:
    unknown = {"UK Region": "Unknown", "LAD Code": "Unknown", "Local Authority": "Unknown"}
    row = _read("resettled_by_local_authority", tmp_path, {**AUTHORITY_ROW, **unknown})
    assert row["lad_code"] is None
    assert row["local_authority"] == row["uk_region"] == "Unknown"


def test_a_text_marker_in_a_count_fails_instead_of_becoming_null(tmp_path: Path) -> None:
    with pytest.raises(duckdb.ConversionException):
        _read("family_reunion_visas", tmp_path, {**FAMILY_ROW, "Visas granted": "z"})


def test_warnings_cover_pitfalls() -> None:
    warnings = {table_id: " ".join(table["warnings"]) for table_id, table in _tables().items()}
    for table_id in ("resettled_people", "resettled_by_local_authority"):
        assert "Both count the same arrivals" in warnings[table_id]
    assert "transitional accommodation is probably too high" in warnings["resettled_people"]
    assert "This table cannot show where Afghans live" in warnings["resettled_by_local_authority"]
    assert "Gateway Protection Programme is not included" in warnings["resettled_by_local_authority"]
    assert "From 2026 Q3 it is the latest recorded address" in warnings["resettled_by_local_authority"]
    assert "Applications made inside the UK" in warnings["family_reunion_visas"]
    assert "Do not remove them as duplicates" in warnings["family_reunion_visas"]
