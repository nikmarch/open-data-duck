from __future__ import annotations

import json
import re
from pathlib import Path

import duckdb
import pytest

from odd.registry import load_registry

SOURCE_ID = "moj.criminal-courts"
NAMESPACE = "odd.moj_criminal_courts.latest"
COLLECTION_URL = "https://www.gov.uk/api/content/government/collections/criminal-court-statistics"
RELEASE_URL = "https://www.gov.uk/api/content/government/statistics/criminal-court-statistics-quarterly-{release}"
PAGE = "/government/statistics/criminal-court-statistics-quarterly-"
ODS_URL = "https://example.test/media/abc/ccsq_publication_tables_2026_Q3.ods"
TABLES = ["crown_court_cases", "crown_court_open_duration", "crown_court_trials", "crown_court_waiting_times", "magistrates_cases"]
LAYERS = {
    "crown_court_cases": "Table_C1",
    "crown_court_open_duration": "Table_O3",
    "crown_court_trials": "Table_C2",
    "crown_court_waiting_times": "Table_C6",
    "magistrates_cases": "Table_M1",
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
    fixture = tmp_path / "release.json"
    attachments = [
        {"title": "Criminal court statistics quarterly: July to September 2026", "url": None},
        {"title": "Criminal court statistics quarterly: July to September 2026 (tables)", "url": ODS_URL},
        {"title": "Crown Court open case duration tool", "url": "https://example.test/media/def/cc_open_tool.xlsx"},
        {"title": "Transparency file", "url": "https://example.test/media/ghi/Transparency_files.zip"},
    ]
    fixture.write_text(json.dumps({"details": {"attachments": attachments}}), encoding="utf-8")
    sql = _source()["discovery"]["discover_sql"]
    assert sql.count(RELEASE_URL) == 1
    rows = duckdb.connect().execute(sql.replace(RELEASE_URL, str(fixture))).fetchall()
    assert [row[:2] for row in rows] == [(name, "sql") for name in TABLES]
    return {name: path for name, _, path in rows}


def _sheet(width: int, *rows: list) -> list[list]:
    """A sheet as GDAL hands it over: title and note rows, a header row, then data, all text."""
    lead = [["Table X: something [note 1]"], ["This worksheet contains one table."], ["Source: HMCTS"]]
    return [row + [None] * (width - len(row)) for row in (*lead, *rows)]


def _read(tmp_path: Path, table: str, rows: list[list]) -> list[tuple]:
    """Run the facade SQL on a table that stands in for the st_read sheet."""
    width = len(rows[0])
    connection = duckdb.connect()
    columns = ", ".join(f"Field{index} VARCHAR" for index in range(1, width + 1))
    connection.execute(f"CREATE TABLE sheet (OGC_FID BIGINT, {columns})")
    for index, row in enumerate(rows, start=1):
        connection.execute(f"INSERT INTO sheet VALUES ({', '.join('?' * (width + 1))})", [index, *row])
    path = _paths(tmp_path)[table]
    reader = f"st_read('/vsicurl/{ODS_URL}', layer = '{LAYERS[table]}')"
    assert path.count(reader) == 1
    result = connection.execute(path.replace(reader, "sheet"))
    assert [column[0] for column in result.description] == list(_tables()[table]["columns_hint"])
    return sorted(result.fetchall())


def test_source_metadata() -> None:
    source = _source()
    assert source["status"] == "candidate"
    assert source["categories"] == ["crime-justice"]
    assert [area["code"] for area in source["geography"]] == ["GB-ENG", "GB-WLS"]
    for part in ("Ministry of Justice", "Open Government Licence v3.0", "Changes:"):
        assert part in source["attribution"]
    assert "open-government-licence/version/3" in source["license_url"]
    assert source["requirements"]["duckdb_extensions"] == ["httpfs", "spatial"]
    assert source["discovery"]["namespace"] == NAMESPACE


def test_validation_pairs_use_facades() -> None:
    assert list(_tables()) == TABLES
    for table_id, table in _tables().items():
        [validation] = table["validations"]
        assert table["ref"] == validation["id"] == f"{NAMESPACE}.{table_id}"
        assert validation["compare"] == "exact"
        # The ODS address changes every quarter, so the control looks it up too.
        assert COLLECTION_URL in validation["direct_sql"]
        assert f"layer = '{LAYERS[table_id]}'" in validation["direct_sql"]
        assert f"FROM {table['ref']}" in validation["odd_sql"]
        assert "st_read" not in validation["odd_sql"]


def test_latest_is_the_release_with_the_newest_end_month(tmp_path: Path) -> None:
    # Neither alphabetical order nor list order gives the newest release.
    slugs = ["october-to-december-2025", "july-to-september-2026", "april-to-june-2026", "july-to-september-2014"]
    pages = [f"{PAGE}{slug}" for slug in slugs]
    pages += ["/government/publications/a-guide-to-criminal-court-statistics", f"{PAGE}january-to-march-2020-2"]
    fixture = tmp_path / "collection.json"
    fixture.write_text(json.dumps({"links": {"documents": [{"base_path": page} for page in pages]}}), encoding="utf-8")
    release = _source()["release"]
    sql = release["latest"]["resolve_sql"]
    assert sql.count(COLLECTION_URL) == 1
    assert duckdb.connect().execute(sql.replace(COLLECTION_URL, str(fixture))).fetchall() == [("july-to-september-2026",)]
    assert release["pinned"]["duckdb_setting"] == "moj_criminal_courts_release"


def test_source_sql_is_allowed(tmp_path: Path) -> None:
    source = _source()
    paths = _paths(tmp_path)
    for sql in (source["discovery"]["discover_sql"], source["release"]["latest"]["resolve_sql"]):
        assert sql.count(";") == 1
    for path in paths.values():
        assert ";" not in path
        assert path.count("/vsicurl/https://") == 1
    for sql in (source["discovery"]["discover_sql"], source["release"]["latest"]["resolve_sql"], *paths.values()):
        assert not set(re.findall(r"[a-z0-9_]+", sql.lower())) & BLOCKED_TOKENS


def test_crown_court_cases_keeps_annual_and_quarterly_rows_and_drops_the_header(tmp_path: Path) -> None:
    header = ["Year", "Quarter", "All cases: Receipts", "All cases: disposals", "All cases: open"] + [f"c{i}" for i in range(6, 24)]
    annual = ["2019", "All", "102493", "97372", "38362"] + [str(i) for i in range(6, 24)]
    quarter = ["2026", "Q3", "31393", "29224", "83055"] + [str(i) for i in range(6, 24)]
    rows = _read(tmp_path, "crown_court_cases", _sheet(23, header, annual, quarter))
    assert rows == [
        (2019, "All", 102493, 97372, 38362, *range(6, 24)),
        (2026, "Q3", 31393, 29224, 83055, *range(6, 24)),
    ]


def test_open_duration_and_trials_and_waiting_times_convert_numbers(tmp_path: Path) -> None:
    header = ["Year", "Quarter", "All durations [note 15]"] + [f"band{i}" for i in range(4, 13)]
    rows = _read(tmp_path, "crown_court_open_duration", _sheet(12, header, ["2026", "Q3", "78519"] + [str(i) for i in range(4, 13)]))
    assert rows == [(2026, "Q3", 78519, *range(4, 13))]

    header = ["Year", "Quarter", "Total number of trials [note 10][note 17]"] + [f"c{i}" for i in range(4, 11)]
    trials = ["2026", "Q3", "8122", "3627", "0.44656488549618301", "2487", "0.30620536813592703", "2008", "0.24722974636789", "6185"]
    [row] = _read(tmp_path, "crown_court_trials", _sheet(10, header, trials))
    assert row[:4] == (2026, "Q3", 8122, 3627)
    assert row[4] == pytest.approx(0.446565, abs=1e-6)
    assert row[5:] == (2487, pytest.approx(0.306205, abs=1e-6), 2008, pytest.approx(0.247230, abs=1e-6), 6185)

    header = ["Year", "Quarter"] + [f"c{i}" for i in range(3, 28)]
    waits = ["2026", "Q3", "32286", "28389", "11.1428571428571", "29.0414345596635"] + [str(i) for i in range(7, 28)]
    [row] = _read(tmp_path, "crown_court_waiting_times", _sheet(27, header, waits))
    assert row[:4] == (2026, "Q3", 32286, 28389)
    assert row[4] == pytest.approx(11.142857, abs=1e-6)
    assert row[5] == pytest.approx(29.041435, abs=1e-6)
    # The last sheet column, 'Unknown: Total defendants', is not part of the facade.
    assert len(row) == 26


def test_magistrates_cases_strips_the_note_marker_from_the_quarter(tmp_path: Path) -> None:
    header = ["Year", "Quarter", "All cases: Receipts"] + [f"c{i}" for i in range(4, 24)]
    noted = ["2020", "Q3 [note 8]", "262740"] + [str(i) for i in range(4, 24)]
    plain = ["2026", "Q3", "373929"] + [str(i) for i in range(4, 24)]
    rows = _read(tmp_path, "magistrates_cases", _sheet(23, header, noted, plain))
    assert [row[:3] for row in rows] == [(2020, "Q3", 262740), (2026, "Q3", 373929)]


def test_a_text_marker_in_a_count_fails_instead_of_becoming_null(tmp_path: Path) -> None:
    header = ["Year", "Quarter", "All cases: Receipts"] + [f"c{i}" for i in range(4, 24)]
    broken = ["2026", "Q3", "[c]"] + [str(i) for i in range(4, 24)]
    with pytest.raises(duckdb.ConversionException):
        _read(tmp_path, "magistrates_cases", _sheet(23, header, broken))


def test_warnings_cover_pitfalls() -> None:
    tables = _tables()
    for table_id, table in tables.items():
        warnings = " ".join(table["warnings"])
        assert "SET VARIABLE moj_criminal_courts_release = 'july-to-september-2026'" in warnings
        assert "do not pin anything older than july-to-september-2024" in warnings
        if table_id != "crown_court_open_duration":
            assert "Never add them together" in warnings
    for table_id in ("crown_court_cases", "magistrates_cases"):
        warnings = " ".join(tables[table_id]["warnings"])
        assert "Do not add quarters" in warnings
        assert "parts of the total" in warnings
    assert "78,519" in " ".join(tables["crown_court_open_duration"]["warnings"])
    assert "fractions of 1, not percentages" in " ".join(tables["crown_court_trials"]["warnings"])
    assert "Do not add or average them" in " ".join(tables["crown_court_waiting_times"]["warnings"])
    assert "Q3 [note 8]" in " ".join(tables["magistrates_cases"]["warnings"])
