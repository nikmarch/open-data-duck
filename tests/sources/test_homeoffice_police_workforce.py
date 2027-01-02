from __future__ import annotations

import json
import re
from pathlib import Path

import duckdb
import pytest

from odd.registry import load_registry
from odd.source_sql_policy import check_source_sql

SOURCE_ID = "homeoffice.police-workforce"
NAMESPACE = "odd.homeoffice_police_workforce.latest"
PAGE_URL = "https://www.gov.uk/api/content/government/statistics/police-workforce-open-data-tables"
ODS_URL = "https://example.test/media/abc/open-data-table-police-workforce-220726.ods"
# Attachment titles as GOV.UK prints them (one has a leading space), with the siblings that must not match.
ATTACHMENTS = {
    "Police workforce, England and Wales, 31 March 2026: workforce open data tables": ODS_URL,
    "Police workforce, England and Wales, 31 March 2026: ethnicity open data tables": "https://example.test/ethnicity.ods",
    "Police workforce, England and Wales, 31 March 2026: joiners open data tables": "https://example.test/joiners.ods",
    " Police workforce, England and Wales, 31 March 2026: promotions open data tables": "https://example.test/promotions.ods",
    "Police workforce, England and Wales, year ending 31 March 2016 to 2020: misconduct data table": "https://example.test/misconduct.ods",
}
SHEET_COLUMNS = [
    "As at 31 March", "Geocode", "Force name", "Region", "Sex", "Rank", "Worker type", "Total (headcount)", "Total (FTE)",
]  # fmt: skip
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


def _path(tmp_path: Path, attachments: dict[str, str] = ATTACHMENTS) -> str:
    fixture = tmp_path / "page.json"
    rows = [{"title": title, "url": url} for title, url in attachments.items()]
    fixture.write_text(json.dumps({"details": {"attachments": rows}}), encoding="utf-8")
    sql = _source()["discovery"]["discover_sql"]
    assert sql.count(PAGE_URL) == 1
    rows = duckdb.connect().execute(sql.replace(PAGE_URL, str(fixture))).fetchall()
    assert [row[:2] for row in rows] == [("workforce", "sql")]
    return rows[0][2]


def _read(tmp_path: Path, *rows: list) -> list[tuple]:
    """Run the facade SQL on a table that stands in for the st_read sheet, typed as GDAL types it."""
    connection = duckdb.connect()
    connection.execute(
        'CREATE TABLE sheet (OGC_FID BIGINT, "As at 31 March" INTEGER, Geocode VARCHAR, "Force name" VARCHAR, '
        'Region VARCHAR, Sex VARCHAR, Rank VARCHAR, "Worker type" VARCHAR, "Total (headcount)" INTEGER, "Total (FTE)" VARCHAR)'
    )
    for index, row in enumerate(rows, start=1):
        connection.execute(f"INSERT INTO sheet VALUES ({', '.join('?' * 10)})", [index, *row])
    path = _path(tmp_path)
    reader = f"st_read('/vsicurl/{ODS_URL}', layer = 'Data')"
    assert path.count(reader) == 1
    result = connection.execute(path.replace(reader, "sheet"))
    assert [column[0] for column in result.description] == list(_table()["columns_hint"])
    return sorted(result.fetchall())


def test_source_metadata() -> None:
    source = _source()
    assert source["status"] == "candidate"
    assert source["categories"] == ["crime-justice"]
    assert [area["code"] for area in source["geography"]] == ["GB-ENG", "GB-WLS"]
    for part in ("Home Office", "Open Government Licence v3.0", "Changes:"):
        assert part in source["attribution"]
    assert "open-government-licence/version/3" in source["license_url"]
    assert source["requirements"]["duckdb_extensions"] == ["httpfs", "spatial"]
    assert source["discovery"]["namespace"] == NAMESPACE
    assert source["release"]["latest"]["url"] == PAGE_URL
    assert _table()["id"] == "workforce"


def test_validation_pair_uses_the_facade() -> None:
    table = _table()
    [validation] = table["validations"]
    assert table["ref"] == validation["id"] == f"{NAMESPACE}.workforce"
    assert validation["compare"] == "exact"
    assert validation["source_release_floats"] is True
    # The ODS address changes every July, so the control looks it up too.
    assert PAGE_URL in validation["direct_sql"]
    assert "layer = 'Data'" in validation["direct_sql"]
    assert f"FROM {table['ref']}" in validation["odd_sql"]
    assert "st_read" not in validation["odd_sql"]
    assert validation["order_by"] == ["year", "worker_type"]


def test_discovery_picks_the_workforce_file_only(tmp_path: Path) -> None:
    source = _source()
    discover_sql = source["discovery"]["discover_sql"]
    assert discover_sql.count(";") == 1
    path = _path(tmp_path)
    assert ";" not in path
    assert path.count("/vsicurl/https://") == 1
    assert f"st_read('/vsicurl/{ODS_URL}', layer = 'Data')" in path
    for sql in (discover_sql, path):
        assert not set(re.findall(r"[a-z0-9_]+", sql.lower())) & BLOCKED_TOKENS
        check_source_sql(SOURCE_ID, sql)
    assert "release" not in source or "pinned" not in source["release"]


def test_discovery_returns_no_table_without_the_workforce_file(tmp_path: Path) -> None:
    others = {title: url for title, url in ATTACHMENTS.items() if url != ODS_URL}
    fixture = tmp_path / "page.json"
    fixture.write_text(json.dumps({"details": {"attachments": [{"title": t, "url": u} for t, u in others.items()]}}), encoding="utf-8")
    sql = _source()["discovery"]["discover_sql"].replace(PAGE_URL, str(fixture))
    assert duckdb.connect().execute(sql).fetchall() == []


def test_facade_types_the_columns_and_writes_not_applicable_as_null(tmp_path: Path) -> None:
    officer = [2026, "E23000001", "Metropolitan Police", "London", "Female", "Constable", "Police Officer", 7654, "7401.37"]
    volunteer = [2026, "E23000001", "Metropolitan Police", "London", "Male", "Special Constable", "Special Constable", 1200, "[z]"]
    btp = [2007, "[z]", "British Transport Police", "[z]", "Male", "Chief Officer", "Police Officer", 2, "2"]
    rows = _read(tmp_path, officer, volunteer, btp)
    assert rows == [
        (2007, None, "British Transport Police", None, "Male", "Chief Officer", "Police Officer", 2, 2.0),
        (2026, "E23000001", "Metropolitan Police", "London", "Female", "Constable", "Police Officer", 7654, pytest.approx(7401.37)),
        (2026, "E23000001", "Metropolitan Police", "London", "Male", "Special Constable", "Special Constable", 1200, None),
    ]


def test_a_new_text_marker_in_fte_fails_instead_of_becoming_null(tmp_path: Path) -> None:
    broken = [2026, "E23000001", "Metropolitan Police", "London", "Female", "Constable", "Police Officer", 7654, "[c]"]
    with pytest.raises(duckdb.ConversionException):
        _read(tmp_path, broken)


def test_warnings_cover_pitfalls() -> None:
    warnings = " ".join(_table()["warnings"])
    assert "headcount or full-time equivalent" in warnings
    assert "150,671" in warnings and "148,702" in warnings
    assert "worker_type = 'Police Officer'" in warnings
    assert "fte is NULL for special constables and police support volunteers" in warnings
    assert "British Transport Police" in warnings and "geocode IS NOT NULL" in warnings
    assert "not every force x sex x rank x year combination has a row" in warnings
    assert "'Not stated'" in warnings
    assert "not the other open data tables" in warnings
    hints = _table()["columns_hint"]
    assert "NULL for British Transport Police" in hints["geocode"]
    assert "NULL for special constables and police support volunteers" in hints["fte"]
