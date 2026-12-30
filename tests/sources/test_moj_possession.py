from __future__ import annotations

import json
import re
from pathlib import Path

import duckdb
import pytest

from odd.registry import load_registry

SOURCE_ID = "moj.possession"
NAMESPACE = "odd.moj_possession.latest"
COLLECTION_URL = "https://www.gov.uk/api/content/government/collections/mortgage-and-landlord-possession-statistics"
RELEASE_URL = "https://www.gov.uk/api/content/government/statistics/mortgage-and-landlord-possession-statistics-{release}"
PAGE = "/government/statistics/mortgage-and-landlord-possession-statistics-"
ZIP_URL = "https://example.test/media/abc/Main_CSVs.zip"
LA_CSV = (
    "year,quarter,possession_type,possession_action,la_code,local_authority,county_ua,region,value\r\n"
    "2019,Q4,Mortgage,Claims,E06000014,York UA,York UA,Yorkshire and The Humber,12\r\n"
    "2026,Q3,Mortgage,Claims,E06000014,York,York UA,Yorkshire and The Humber,9\r\n"
)
# The court file spells the first two columns with a capital letter.
COURT_CSV = (
    "Year,Quarter,possession_type,possession_action,court,region,value\n"
    "1999,Q1,Accelerated_Landlord,Claims,Bow County Court,London,315\n"
)
MAP_CSV = "la_code,local_authority,region,map_1_mortgage_possession_claims\r\nE06000014,York,Yorkshire and The Humber,99.3\r\n"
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
        {"title": "Statistical tables", "url": "https://example.test/media/abc/Tables.ods"},
        {"title": "Mortgage and landlord possession statistical data", "url": ZIP_URL},
    ]
    fixture.write_text(json.dumps({"details": {"attachments": attachments}}), encoding="utf-8")
    sql = _source()["discovery"]["discover_sql"]
    assert sql.count(RELEASE_URL) == 1
    rows = duckdb.connect().execute(sql.replace(RELEASE_URL, str(fixture))).fetchall()
    assert [row[:2] for row in rows] == [("by_local_authority", "sql"), ("by_court", "sql")]
    return {name: path for name, _, path in rows}


def _read(tmp_path: Path, table: str, la_name: str, court_name: str) -> list[tuple]:
    """Run the facade SQL on a folder that stands in for the ZIP."""
    archive = tmp_path / "archive"
    for name, text in ((la_name, LA_CSV), (court_name, COURT_CSV), ("MAP_CSV.csv", MAP_CSV)):
        member = archive / name
        member.parent.mkdir(parents=True, exist_ok=True)
        member.write_text(text, encoding="utf-8", newline="")
    path = _paths(tmp_path)[table]
    assert path.count(f"zip://{ZIP_URL}/**") == 1
    result = duckdb.connect().execute(path.replace(f"zip://{ZIP_URL}/**", f"{archive}/**"))
    assert [column[0] for column in result.description] == list(_tables()[table]["columns_hint"])
    return sorted(result.fetchall())


def test_source_metadata() -> None:
    source = _source()
    assert source["status"] == "candidate"
    assert source["categories"] == ["property-housing"]
    assert [area["code"] for area in source["geography"]] == ["GB-ENG", "GB-WLS"]
    for part in ("Ministry of Justice", "Open Government Licence v3.0", "Changes:"):
        assert part in source["attribution"]
    assert "open-government-licence/version/3" in source["license_url"]
    assert source["requirements"]["duckdb_extensions"] == ["httpfs", {"name": "zipfs", "repository": "community"}]
    assert source["discovery"]["namespace"] == NAMESPACE


def test_validation_pairs_use_facades() -> None:
    assert list(_tables()) == ["by_local_authority", "by_court"]
    for table_id, table in _tables().items():
        [validation] = table["validations"]
        assert table["ref"] == validation["id"] == f"{NAMESPACE}.{table_id}"
        assert validation["compare"] == "exact"
        # The ZIP address changes every quarter, so the control looks it up too.
        assert COLLECTION_URL in validation["direct_sql"]
        assert f"FROM {table['ref']}" in validation["odd_sql"]
        assert "read_csv" not in validation["odd_sql"]


def test_latest_is_the_release_with_the_newest_end_month(tmp_path: Path) -> None:
    # Neither alphabetical order nor list order gives the newest release.
    slugs = ["october-to-december-2025", "july-to-september-2026", "april-to-june-2026", "quarterly-april-to-june-2018"]
    pages = [f"{PAGE}{slug}" for slug in slugs]
    pages += [f"{PAGE}earlier-editions-in-the-series", f"{PAGE}october-december-2013", f"{PAGE}-2"]
    fixture = tmp_path / "collection.json"
    fixture.write_text(json.dumps({"links": {"documents": [{"base_path": page} for page in pages]}}), encoding="utf-8")
    release = _source()["release"]
    sql = release["latest"]["resolve_sql"]
    assert sql.count(COLLECTION_URL) == 1
    assert duckdb.connect().execute(sql.replace(COLLECTION_URL, str(fixture))).fetchall() == [("july-to-september-2026",)]
    assert release["pinned"]["duckdb_setting"] == "moj_possession_release"


def test_source_sql_is_allowed(tmp_path: Path) -> None:
    source = _source()
    paths = _paths(tmp_path)
    for sql in (source["discovery"]["discover_sql"], source["release"]["latest"]["resolve_sql"]):
        assert sql.count(";") == 1
    for path in paths.values():
        assert ";" not in path
    for sql in (source["discovery"]["discover_sql"], source["release"]["latest"]["resolve_sql"], *paths.values()):
        assert not set(re.findall(r"[a-z0-9_]+", sql.lower())) & BLOCKED_TOKENS


# File names in the releases of 2026 Q3, 2026 Q1 and 2025 Q4.
@pytest.mark.parametrize(
    ("la_name", "court_name"),
    [("LA CSV.csv", "court CSV.csv"), ("CSVs/LA CSV.csv", "CSVs/court CSV.csv"), ("LA_CSV.csv", "Court_CSV.csv")],
)
def test_each_table_reads_only_its_own_file(tmp_path: Path, la_name: str, court_name: str) -> None:
    # 'York UA' and 'York' are the same council.
    assert _read(tmp_path, "by_local_authority", la_name, court_name) == [
        (2019, "Q4", "Mortgage", "Claims", "E06000014", "York", "York UA", "Yorkshire and The Humber", 12),
        (2026, "Q3", "Mortgage", "Claims", "E06000014", "York", "York UA", "Yorkshire and The Humber", 9),
    ]
    assert _read(tmp_path, "by_court", la_name, court_name) == [
        (1999, "Q1", "Accelerated_Landlord", "Claims", "Bow County Court", "London", 315),
    ]


def test_warnings_cover_pitfalls() -> None:
    tables = _tables()
    for table in tables.values():
        warnings = " ".join(table["warnings"])
        for part in (
            "Never add claims, orders, warrants and repossessions together",
            "do not say if the landlord is private or social",
            "county court bailiffs",
            "A missing row means zero",
            "SET VARIABLE moj_possession_release = 'july-to-september-2026'",
        ):
            assert part in warnings
    assert "Keep 'Not Identified' in national totals" in " ".join(tables["by_local_authority"]["warnings"])
    assert "where the court is, not where the home is" in " ".join(tables["by_court"]["warnings"])
