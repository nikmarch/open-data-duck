from __future__ import annotations

import json
import re
from pathlib import Path

import duckdb
import pytest

from odd.registry import load_registry

SOURCE_ID = "moj.family-courts"
NAMESPACE = "odd.moj_family_courts.latest"
COLLECTION_URL = "https://www.gov.uk/api/content/government/collections/family-court-statistics-quarterly"
RELEASE_URL = "https://www.gov.uk/api/content/government/statistics/family-court-statistics-quarterly-{release}"
PAGE = "/government/statistics/family-court-statistics-quarterly-"
FILES = {
    "cases_by_area": "DFJ and Region",
    "children_act_duration": "Children Act 26 Weeks",
    "divorce_timeliness": "Divorce Timeliness",
    "domestic_violence_orders": "Domestic Violence National",
}
ROWS = {
    "cases_by_area": {
        "category": "Private Law", "stage": "Start", "year": "2026", "quarter": "3",
        "dfj_new": "West Yorkshire", "region": "North East", "count": "900", "cases": "450",
    },
    "children_act_duration": {
        "Case_Type": "Children Act (Public)", "Region": "London", "DFJ": "West London", "Type": "1 Care/Supervision",
        "year": None, "quarter": "2026-Q3", "Number_of_disposals": "81", "Mean_duration": "36.100000",
        "Median_duration": "30.85700000", "Percentage_Disposed_in_26_weeks": "0.380510",
    },
    "divorce_timeliness": {
        "stage": "Decree Absolute", "year": None, "quarter": "2026 Q3", "case_type": "All", "law": "New",
        "count": "26140", "mean_weeks": "56.944", "median_weeks": "38.286",
    },
    "domestic_violence_orders": {
        "YEAR": "2026", "QUARTER": "3", "CASE_TYPE": "Domestic Violence", "Type": "Orders made",
        "Order_type": "Occupation", "Exparte_or_On_Notice": "Exparte", "Power_of_arrest": "n/a", "Total": "30",
    },
}  # fmt: skip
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
    fixture = tmp_path / "release.json"
    attachments = [
        {"title": "Family Court Tables", "url": "https://example.test/tables.ods"},
        {"title": "Court of Protection CSVs: July to September 2026", "url": "https://example.test/CoP.zip"},
        {"title": "Family Court CSVs (national and sub national): July to September 2026", "url": "https://example.test/FCSQ.zip"},
    ]
    fixture.write_text(json.dumps({"details": {"attachments": attachments}}), encoding="utf-8")
    sql = _source()["discovery"]["discover_sql"]
    assert sql.count(RELEASE_URL) == 1
    rows = duckdb.connect().execute(sql.replace(RELEASE_URL, str(fixture))).fetchall()
    assert {reader for _, reader, _ in rows} == {"sql"}
    return {name: path for name, _, path in rows}


def _read(tmp_path: Path, table: str, *rows: dict[str, str | None]) -> list[dict]:
    """Run the facade SQL on a real CSV file, so the CSV options are tested too."""
    csv = tmp_path / "file.csv"
    lines = [",".join(ROWS[table])]
    for changes in rows or ({},):
        assert changes.keys() <= ROWS[table].keys()
        lines.append(",".join(value or "" for value in {**ROWS[table], **changes}.values()))
    csv.write_text("\n".join(lines) + "\n", encoding="utf-8")
    sql, count = re.subn(r"zip://[^']*\.csv", str(csv), _paths(tmp_path)[table])
    assert count == 1
    result = duckdb.connect().execute(sql)
    names = [column[0] for column in result.description]
    assert names == list(_tables()[table]["columns_hint"])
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
    assert list(_tables()) == list(FILES)


@pytest.mark.parametrize("table_id", FILES)
def test_validation_pair_uses_facade(table_id: str) -> None:
    table = _tables()[table_id]
    [validation] = table["validations"]
    assert table["ref"] == validation["id"] == f"{NAMESPACE}.{table_id}"
    assert validation["compare"] == "exact"
    # The ZIP URL changes every quarter, so the control looks it up too.
    assert COLLECTION_URL in validation["direct_sql"]
    assert f"/*{FILES[table_id]}*.csv" in validation["direct_sql"]
    assert f"FROM {table['ref']}" in validation["odd_sql"]
    assert "read_csv" not in validation["odd_sql"]


def test_latest_is_the_release_with_the_newest_end_month(tmp_path: Path) -> None:
    # Neither alphabetical order nor list order gives the newest release.
    slugs = ["october-to-december-2025", "july-2014-to-september-2014", "july-to-september-2026", "april-to-june-2026"]
    pages = [f"{PAGE}{slug}" for slug in slugs] + ["/government/publications/guide-to-family-court-statistics"]
    fixture = tmp_path / "collection.json"
    fixture.write_text(json.dumps({"links": {"documents": [{"base_path": page} for page in pages]}}), encoding="utf-8")
    release = _source()["release"]
    sql = release["latest"]["resolve_sql"]
    assert sql.count(COLLECTION_URL) == 1
    assert duckdb.connect().execute(sql.replace(COLLECTION_URL, str(fixture))).fetchall() == [("july-to-september-2026",)]
    assert release["pinned"]["duckdb_setting"] == "moj_family_courts_release"


def test_discovery_finds_the_family_court_zip(tmp_path: Path) -> None:
    source = _source()
    paths = _paths(tmp_path)
    assert list(paths) == list(FILES)
    for sql in (source["discovery"]["discover_sql"], source["release"]["latest"]["resolve_sql"], *paths.values()):
        assert sql.count(";") <= 1
        assert not set(re.findall(r"[a-z0-9_]+", sql.lower())) & BLOCKED_TOKENS
    for table_id, file in FILES.items():
        assert f"read_csv('zip://https://example.test/FCSQ.zip/*{file}*.csv'" in paths[table_id]


def test_cases_row_is_typed(tmp_path: Path) -> None:
    [row] = _read(tmp_path, "cases_by_area")
    assert list(row.values()) == [2026, "Q3", "Private Law", "Start", "North East", "West Yorkshire", 450, 900]


@pytest.mark.parametrize(
    ("region", "area", "expected"),
    [
        ("NORTH EAST", "Leeds DFJ", ("North East", "Leeds")),
        ("MIDLANDS", "Birmingham DJF", ("Midlands", "Birmingham")),
        ("LONDON", "London FRC", ("London", "London FRC")),
        ("COURT TRIBUNAL SERVICE CENTRE", "COURT TRIBUNAL SERVICE CENTRE", ("Court Tribunal Service Centre",) * 2),
        ("Other and unknown", "Other and unknown", ("Other and unknown",) * 2),
        ("SOUTH EAST", '"Kent, Surrey and Sussex FRC"', ("South East", "Kent, Surrey and Sussex FRC")),
        (None, None, (None, None)),
    ],
)
def test_region_and_area_names(tmp_path: Path, region: str | None, area: str | None, expected: tuple) -> None:
    [row] = _read(tmp_path, "cases_by_area", {"region": region, "dfj_new": area})
    assert (row["region"], row["area"]) == expected


def test_split_rows_are_added(tmp_path: Path) -> None:
    unknown = {"dfj_new": None, "region": "North West"}
    [row] = _read(
        tmp_path, "cases_by_area", {**unknown, "count": "2", "cases": "0"}, {**unknown, "count": "0", "cases": "3"}
    )  # fmt: skip
    assert (row["cases"], row["applications_or_orders"]) == (3, 2)


def test_two_spellings_of_end_are_one_stage(tmp_path: Path) -> None:
    [row] = _read(tmp_path, "cases_by_area", {"stage": "End"}, {"stage": "end", "count": "1", "cases": "0"})
    assert (row["stage"], row["cases"], row["applications_or_orders"]) == ("End", 450, 901)


def test_care_applications_are_missing_not_zero(tmp_path: Path) -> None:
    [row] = _read(tmp_path, "cases_by_area", {"category": "Care and Supervision", "count": "0"})
    assert (row["cases"], row["applications_or_orders"]) == (450, None)


@pytest.mark.parametrize("missing", [None, "NULL", "NA"])
def test_divorce_has_no_cases(tmp_path: Path, missing: str | None) -> None:
    [row] = _read(tmp_path, "cases_by_area", {"category": "Divorce", "stage": "Petition", "cases": missing})
    assert (row["stage"], row["cases"], row["applications_or_orders"]) == ("Petition", None, 900)


def test_an_unknown_marker_fails_instead_of_becoming_null(tmp_path: Path) -> None:
    with pytest.raises(duckdb.ConversionException):
        _read(tmp_path, "cases_by_area", {"cases": "[c]"})


def test_duration_row_is_typed(tmp_path: Path) -> None:
    [row] = _read(tmp_path, "children_act_duration", {"year": "NULL"})
    assert list(row.values()) == [
        "Quarter", 2026, "Q3", "Care and Supervision", "Court area", "London", "West London", 81, 36.1, 30.857, 0.38051,
    ]  # fmt: skip


@pytest.mark.parametrize(("region", "level"), [("England and Wales", "England and Wales"), ("Wales", "Region")])
def test_yearly_duration_row(tmp_path: Path, region: str, level: str) -> None:
    changes = {"Region": region, "DFJ": "All", "Type": "2 Private Law", "year": "2025", "quarter": "NULL"}
    [row] = _read(tmp_path, "children_act_duration", changes)
    assert [row[key] for key in ("period_type", "year", "quarter", "category", "area_level")] == [
        "Year", 2025, None, "Private Law", level,
    ]  # fmt: skip


def test_divorce_rows(tmp_path: Path) -> None:
    quarter, year = _read(
        tmp_path, "divorce_timeliness", {}, {"stage": "Petition", "year": "2025", "quarter": None, "mean_weeks": None, "median_weeks": None}
    )  # fmt: skip
    assert list(quarter.values()) == ["Quarter", 2026, "Q3", "Decree Absolute", "All", "New", 26140, 56.944, 38.286]
    assert list(year.values()) == ["Year", 2025, None, "Petition", "All", "New", 26140, None, None]


def test_domestic_violence_rows(tmp_path: Path) -> None:
    old = {"YEAR": "2009", "CASE_TYPE": "n/a", "Type": "Order made", "Exparte_or_On_Notice": "n/a"}
    new, child, before_2011 = _read(tmp_path, "domestic_violence_orders", {}, {"CASE_TYPE": "Childrens Act"}, old)
    assert list(new.values()) == [2026, "Q3", "Orders made", "Occupation", "Exparte", "Domestic Violence", 30]
    assert child["case_type"] == "Children Act"
    assert (before_2011["measure"], before_2011["notice"], before_2011["case_type"]) == ("Orders made", None, None)


@pytest.mark.parametrize(
    ("table_id", "parts"),
    [
        ("cases_by_area", ("Use cases for every category except divorce", "never add the two", "2014 Q3", "2024 Q4", "Area names differ")),
        ("children_act_duration", ("Never add the two", "Do not average", "only quarterly rows")),
        ("divorce_timeliness", ("Never add 'All' to its parts", "Use median_weeks", "20 weeks")),
        ("domestic_violence_orders", ("Always filter measure", "loses 2009 and 2010", "not crimes")),
    ],
)
def test_warnings_cover_pitfalls(table_id: str, parts: tuple[str, ...]) -> None:
    warnings = " ".join(_tables()[table_id]["warnings"])
    for part in (*parts, "SET VARIABLE moj_family_courts_release = 'july-to-september-2026'"):
        assert part in warnings
