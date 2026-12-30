from __future__ import annotations

import datetime
import json
import re
from pathlib import Path

import duckdb
import pytest

from odd.registry import load_registry

SOURCE_ID = "moj.prison-population"
NAMESPACE = "odd.moj_prison_population.latest"
COLLECTION_URL = "https://www.gov.uk/api/content/government/collections/offender-management-statistics-quarterly"
RELEASE_URL = "https://www.gov.uk/api/content/government/statistics/offender-management-statistics-quarterly-{release}"
PAGE = "/government/statistics/offender-management-statistics-quarterly-"
ROW = {
    "view": "b Establishment*Sex*Custody type",
    "Date": "2026-09",
    "Establishment": "Peterborough (Female)",
    "Sex": "Female",
    "Age / Custody / Offence / Ethnicity breakdown": "Recalls",
    "Population": "41",
}
# Words the native source SQL policy rejects, also inside string literals.
BLOCKED_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
}  # fmt: skip


def _source() -> dict:
    registry = load_registry(Path("registry/sources.yml"))
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _table() -> dict:
    [table] = _source()["tables"]
    return table


def _path(tmp_path: Path) -> str:
    fixture = tmp_path / "release.json"
    attachments = [
        {"title": "Prison population: 30 September 2026", "url": "https://example.test/tables.ods"},
        {"title": "Prison population data tool: 30 September 2026", "url": "https://example.test/tool.xlsx"},
    ]
    fixture.write_text(json.dumps({"details": {"attachments": attachments}}), encoding="utf-8")
    sql = _source()["discovery"]["discover_sql"]
    assert sql.count(RELEASE_URL) == 1
    [(name, reader, path)] = duckdb.connect().execute(sql.replace(RELEASE_URL, str(fixture))).fetchall()
    assert (name, reader) == ("prison_population", "sql")
    return path


def _read(tmp_path: Path, **changes: str | None) -> dict:
    """Run the facade SQL on one upstream row, as text like read_xlsx returns it."""
    upstream = {**ROW, **changes}
    connection = duckdb.connect()
    columns = ", ".join(f'"{name}" VARCHAR' for name in upstream)
    marks = ", ".join("?" * len(upstream))
    connection.execute(f"CREATE TABLE sheet ({columns})")
    connection.execute(f"INSERT INTO sheet VALUES ({marks})", list(upstream.values()))
    sql, count = re.subn(r"read_xlsx\([^)]*\)", "sheet", _path(tmp_path))
    assert count == 1
    result = connection.execute(sql)
    names = [column[0] for column in result.description]
    assert names == list(_table()["columns_hint"])
    [row] = result.fetchall()
    return dict(zip(names, row))


def test_source_metadata() -> None:
    source = _source()
    assert source["status"] == "candidate"
    assert source["categories"][0] == "crime-justice"
    assert [area["code"] for area in source["geography"]] == ["GB-ENG", "GB-WLS"]
    for part in ("Ministry of Justice", "Open Government Licence v3.0", "Changes:"):
        assert part in source["attribution"]
    assert "open-government-licence/version/3" in source["license_url"]
    assert source["requirements"]["duckdb_extensions"] == ["httpfs", "excel"]
    assert source["discovery"]["namespace"] == NAMESPACE
    assert source["discovery"]["force_download"] is True


def test_validation_pair_uses_facade() -> None:
    table = _table()
    [validation] = table["validations"]
    assert table["ref"] == validation["id"] == f"{NAMESPACE}.prison_population"
    assert validation["compare"] == "exact"
    # The file URL changes every quarter, so the control looks it up too.
    assert COLLECTION_URL in validation["direct_sql"]
    assert f"FROM {table['ref']}" in validation["odd_sql"]
    assert "read_xlsx" not in validation["odd_sql"]


def test_latest_is_the_release_with_the_newest_end_month(tmp_path: Path) -> None:
    # Neither alphabetical order nor list order gives the newest release.
    slugs = ["october-to-december-2025", "april-to-june-2026", "january-to-march-2026", "july-to-september-2025"]
    pages = [f"{PAGE}{slug}" for slug in slugs]
    pages.append("/government/statistics/offender-management-statistics-quarterly-and-annual-changes")
    fixture = tmp_path / "collection.json"
    fixture.write_text(json.dumps({"links": {"documents": [{"base_path": page} for page in pages]}}), encoding="utf-8")
    release = _source()["release"]
    sql = release["latest"]["resolve_sql"]
    assert sql.count(COLLECTION_URL) == 1
    assert duckdb.connect().execute(sql.replace(COLLECTION_URL, str(fixture))).fetchall() == [("april-to-june-2026",)]
    assert release["pinned"]["duckdb_setting"] == "moj_prison_population_release"


def test_discovery_finds_the_data_tool_by_title(tmp_path: Path) -> None:
    source = _source()
    path = _path(tmp_path)
    for sql in (source["discovery"]["discover_sql"], source["release"]["latest"]["resolve_sql"], path):
        assert sql.count(";") <= 1
        assert not set(re.findall(r"[a-z0-9_]+", sql.lower())) & BLOCKED_TOKENS
    assert "read_xlsx('https://example.test/tool.xlsx', sheet = 'PT Data', header = true, all_varchar = true)" in path


def test_row_is_typed(tmp_path: Path) -> None:
    assert list(_read(tmp_path).values()) == [
        datetime.date(2026, 9, 30), "Peterborough (Female)", "Female", "custody_type", "Recalls", 41, False,
    ]  # fmt: skip


@pytest.mark.parametrize(
    ("view", "breakdown"),
    [
        ("a Establishment*Sex*Age band", "age"),
        ("c Establishment*Sex*Offence group", "offence"),
        ("d Establishment*Sex*Ethnicity", "ethnicity"),
        ("e Establishment*Sex*Nationality", "e Establishment*Sex*Nationality"),
    ],
)
def test_breakdown_names(tmp_path: Path, view: str, breakdown: str) -> None:
    assert _read(tmp_path, view=view)["breakdown"] == breakdown


@pytest.mark.parametrize("printed", [None, "NA", "[c]"])
def test_hidden_count_is_null_and_flagged(tmp_path: Path, printed: str | None) -> None:
    row = _read(tmp_path, Population=printed)
    assert (row["prisoners"], row["suppressed"]) == (None, True)


def test_zero_is_a_real_count(tmp_path: Path) -> None:
    row = _read(tmp_path, Population="0")
    assert (row["prisoners"], row["suppressed"]) == (0, False)


def test_an_unknown_marker_fails_instead_of_becoming_null(tmp_path: Path) -> None:
    with pytest.raises(duckdb.ConversionException):
        _read(tmp_path, Population="12 [rev]")


def test_warnings_cover_pitfalls() -> None:
    warnings = " ".join(_table()["warnings"])
    for part in (
        "Always filter breakdown to one of them",
        "Do not add dates together",
        "Do not read NULL as zero",
        "Sums are too low",
        "SET VARIABLE moj_prison_population_release = 'april-to-june-2026'",
        "older workbooks have other columns",
    ):
        assert part in warnings
