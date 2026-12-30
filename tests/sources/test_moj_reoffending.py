from __future__ import annotations

import datetime
import json
import re
from pathlib import Path

import duckdb
import pytest

from odd.registry import load_registry

SOURCE_ID = "moj.reoffending"
NAMESPACE = "odd.moj_reoffending.latest"
COLLECTION_URL = "https://www.gov.uk/api/content/government/collections/proven-reoffending-statistics"
RELEASE_URL = "https://www.gov.uk/api/content/government/statistics/proven-reoffending-statistics-{release}"
PAGE = "/government/statistics/proven-reoffending-statistics-"
ROW = {
    "Cohort": "Jan 2024 to Dec 2024",
    "Category": "Police force area by Index Offence",
    "Adult / Child": "Adult",
    "Geography": "Warwickshire ",
    "Subcategory 1": "Theft",
    "offenders": "152",
    "reoffenders": "35",
    "reoffences": "91",
    "Number of previous offences": "632",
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
        {"title": "Geographical data tool, January 2024 to December 2024", "url": "https://example.test/tool.xlsx"},
        {"title": "CSV format of data tool", "url": "https://example.test/CSV.zip"},
    ]
    fixture.write_text(json.dumps({"details": {"attachments": attachments}}), encoding="utf-8")
    sql = _source()["discovery"]["discover_sql"]
    assert sql.count(RELEASE_URL) == 1
    [(name, reader, path)] = duckdb.connect().execute(sql.replace(RELEASE_URL, str(fixture))).fetchall()
    assert (name, reader) == ("by_area", "sql")
    return path


def _read(tmp_path: Path, *rows: dict[str, str | None]) -> list[dict]:
    """Run the facade SQL on upstream rows, as text like read_csv returns them."""
    upstream = [{**ROW, **changes} for changes in rows or ({},)]
    if any("Adult / Juvenile" in row for row in upstream):
        for row in upstream:
            del row["Adult / Child"]
    connection = duckdb.connect()
    columns = ", ".join(f'"{name}" VARCHAR' for name in upstream[0])
    connection.execute(f"CREATE TABLE file ({columns})")
    marks = ", ".join("?" * len(upstream[0]))
    for row in upstream:
        connection.execute(f"INSERT INTO file VALUES ({marks})", list(row.values()))
    sql, count = re.subn(r"read_csv\([^)]*\)", "file", _path(tmp_path))
    assert count == 1
    result = connection.execute(sql)
    names = [column[0] for column in result.description]
    assert names == list(_table()["columns_hint"])
    return [dict(zip(names, row)) for row in result.fetchall()]


def test_source_metadata() -> None:
    source = _source()
    assert source["status"] == "candidate"
    assert source["categories"][0] == "crime-justice"
    assert [area["code"] for area in source["geography"]] == ["GB-ENG", "GB-WLS"]
    for part in ("Ministry of Justice", "Open Government Licence v3.0", "Changes:"):
        assert part in source["attribution"]
    assert "open-government-licence/version/3" in source["license_url"]
    assert source["requirements"]["duckdb_extensions"] == ["httpfs", {"name": "zipfs", "repository": "community"}]
    assert source["discovery"]["namespace"] == NAMESPACE


def test_validation_pair_uses_facade() -> None:
    table = _table()
    [validation] = table["validations"]
    assert table["ref"] == validation["id"] == f"{NAMESPACE}.by_area"
    assert validation["compare"] == "exact"
    # The ZIP URL changes every quarter, so the control looks it up too.
    assert COLLECTION_URL in validation["direct_sql"]
    assert f"FROM {table['ref']}" in validation["odd_sql"]
    assert "read_csv" not in validation["odd_sql"]


def test_latest_is_the_release_with_the_newest_end_month(tmp_path: Path) -> None:
    # Neither alphabetical order nor list order gives the newest release, and the
    # publisher does not always write the page address in the same way.
    slugs = ["july-2022-to-september-2022", "july-and-september-2023", "october-to-december-2024", "july-to-september-2024"]
    pages = [f"{PAGE}{slug}" for slug in slugs] + ["/government/statistics/proven-reoffending-statistics-2010"]
    fixture = tmp_path / "collection.json"
    fixture.write_text(json.dumps({"links": {"documents": [{"base_path": page} for page in pages]}}), encoding="utf-8")
    release = _source()["release"]
    sql = release["latest"]["resolve_sql"]
    assert sql.count(COLLECTION_URL) == 1
    assert duckdb.connect().execute(sql.replace(COLLECTION_URL, str(fixture))).fetchall() == [("october-to-december-2024",)]
    assert release["pinned"]["duckdb_setting"] == "moj_reoffending_release"


def test_discovery_finds_the_zip_by_title(tmp_path: Path) -> None:
    source = _source()
    path = _path(tmp_path)
    for sql in (source["discovery"]["discover_sql"], source["release"]["latest"]["resolve_sql"], path):
        assert sql.count(";") <= 1
        assert not set(re.findall(r"[a-z0-9_]+", sql.lower())) & BLOCKED_TOKENS
    assert "read_csv('zip://https://example.test/CSV.zip/*eographic*.csv', header = true, all_varchar = true)" in path


def test_row_is_typed(tmp_path: Path) -> None:
    [row] = _read(tmp_path)
    assert list(row.values()) == [
        datetime.date(2024, 1, 1), datetime.date(2024, 12, 31), "Police force area", "Warwickshire", "Adult",
        "index_offence", "Theft", 152, 35, 91, 632,
    ]  # fmt: skip


@pytest.mark.parametrize(
    ("printed", "area_level", "breakdown"),
    [
        ("England and Wales total", "England and Wales", "total"),
        ("LTLA by Age", "LTLA", "age"),
        ("YOT by Ethnicity", "YOT", "ethnicity"),
        ("County by Sex", "County", "sex"),
    ],
)
def test_category_is_split(tmp_path: Path, printed: str, area_level: str, breakdown: str) -> None:
    [row] = _read(tmp_path, {"Category": printed})
    assert (row["area_level"], row["breakdown"]) == (area_level, breakdown)


def test_total_row_has_a_name(tmp_path: Path) -> None:
    [row] = _read(tmp_path, {"Category": "UTLA total", "Subcategory 1": "-"})
    assert row["category"] == "All"


def test_two_spellings_of_not_recorded_are_added(tmp_path: Path) -> None:
    ethnicity = {"Category": "LTLA by Ethnicity"}
    [row] = _read(tmp_path, {**ethnicity, "Subcategory 1": "Not recorded"}, {**ethnicity, "Subcategory 1": "Not Recorded", "offenders": "8"})
    assert (row["category"], row["offenders"], row["reoffenders"]) == ("Not recorded", 160, 70)


def test_sum_with_a_hidden_part_is_hidden(tmp_path: Path) -> None:
    [row] = _read(tmp_path, {"Subcategory 1": "Not recorded"}, {"Subcategory 1": "Not Recorded", "offenders": None})
    assert (row["offenders"], row["reoffenders"]) == (None, 70)


@pytest.mark.parametrize("printed", [None, "NA"])
def test_hidden_offenders_are_null(tmp_path: Path, printed: str | None) -> None:
    [row] = _read(tmp_path, {"offenders": printed, "reoffenders": "0"})
    assert (row["offenders"], row["reoffenders"]) == (None, 0)


def test_older_header_and_label_for_children(tmp_path: Path) -> None:
    [row] = _read(tmp_path, {"Adult / Juvenile": "Juvenile"})
    assert row["age_group"] == "Child"


def test_an_unknown_marker_fails_instead_of_becoming_null(tmp_path: Path) -> None:
    with pytest.raises(duckdb.ConversionException):
        _read(tmp_path, {"offenders": "<6"})


def test_warnings_cover_pitfalls() -> None:
    warnings = " ".join(_table()["warnings"])
    for part in (
        "Always filter to one area_level and one breakdown",
        "Do not average the rates",
        "It is not zero",
        "up to four times",
        "for adults only",
        "October 2015",
        "Scotland and Northern Ireland",
        "SET VARIABLE moj_reoffending_release = 'october-to-december-2024'",
    ):
        assert part in warnings
