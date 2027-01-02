from __future__ import annotations

import json
import re
from pathlib import Path

import duckdb
import pytest

from odd.registry import load_registry

SOURCE_ID = "homeoffice.modern-slavery"
NAMESPACE = "odd.homeoffice_modern_slavery.latest"
COLLECTION_URL = "https://www.gov.uk/api/content/government/collections/national-referral-mechanism-statistics"
RELEASE_URL = "https://www.gov.uk/api/content/government/statistics/modern-slavery-nrm-and-dtn-statistics-{release}"
RELEASE = "year-ending-september-2026"
XLSX_URL = "https://example.test/media/abc/national-referral-mechanism-statistics-year-to-september-2026-pivot-tables.xlsx"
SHEETS = {
    "conclusive_grounds_decisions": "CG - Pivot 6 Grouped Table",
    "duty_to_notify_reports": "DtN - Pivot 10 Grouped Table",
    "reasonable_grounds_decisions": "RG - Pivot 4 Grouped Table",
    "referrals": "Referrals - Pivot 2 Grouped Tab",
}
COUNTS = {"referrals", "decisions", "reports"}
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
    """Run discovery against a release page fixture with the same attachments as the real one."""
    fixture = tmp_path / "release.json"
    attachments = [
        {"title": "Modern Slavery: NRM and DtN statistics, year ending September 2026", "url": "/government/statistics/x/html"},
        {"title": "pivot data tables", "url": XLSX_URL},
        {"title": "static data tables", "url": "https://example.test/media/abd/national-referral-mechanism-statistics-year-to-september-2026-static-tables.ods"},
        {"title": "Annex data tables", "url": "https://example.test/media/abe/annex-devolving-child-decision-making-pilot-programme-statistics.ods"},
    ]
    fixture.write_text(json.dumps({"details": {"attachments": attachments}}), encoding="utf-8")
    sql = _source()["discovery"]["discover_sql"]
    assert sql.count(RELEASE_URL) == 1
    rows = duckdb.connect().execute(sql.replace(RELEASE_URL, str(fixture))).fetchall()
    assert [(name, reader) for name, reader, _ in rows] == [(name, "sql") for name in SHEETS]
    return {name: path for name, _, path in rows}


def _facade_over(tmp_path: Path, table_id: str, rows: list[dict]) -> duckdb.DuckDBPyRelation:
    """Run the facade SQL over fixture rows keyed by the publisher's headers."""
    path = _paths(tmp_path)[table_id]
    assert f"read_xlsx('{XLSX_URL}', sheet = '{SHEETS[table_id]}', header = true, all_varchar = true)" in path
    sql, replaced = re.subn(r"read_xlsx\([^)]*\)", "fixture", path)
    assert replaced == 1
    con = duckdb.connect()
    headers = re.findall(r'"([^"]+)"', sql.split("FROM fixture")[0])
    con.execute(f"CREATE TABLE fixture ({', '.join(f'\"{header}\" VARCHAR' for header in headers)})")
    for row in rows:
        con.execute(f"INSERT INTO fixture VALUES ({', '.join('?' for _ in headers)})", [row.get(h) for h in headers])
    return con.sql(sql)


def test_source_metadata() -> None:
    source = _source()
    assert source["status"] == "candidate"
    assert source["categories"] == ["crime-justice", "conflict-humanitarian"]
    assert [area["code"] for area in source["geography"]] == ["GB"]
    assert source["license_url"] == "https://www.nationalarchives.gov.uk/doc/open-government-licence/version/3/"
    for part in ("Home Office", "Crown copyright", "Open Government Licence v3.0", "Changes:"):
        assert part in source["attribution"]
    assert source["requirements"]["duckdb_extensions"] == ["httpfs", "excel"]
    assert source["discovery"]["namespace"] == NAMESPACE
    assert source["discovery"]["force_download"] is True
    assert list(_tables()) == ["referrals", "reasonable_grounds_decisions", "conclusive_grounds_decisions", "duty_to_notify_reports"]
    for table_id, table in _tables().items():
        assert table["ref"] == f"{NAMESPACE}.{table_id}"
        [validation] = table["validations"]
        assert validation["id"] == table["ref"]
        assert validation["compare"] == "exact"
        assert validation["source_release_floats"] is True
        # The workbook address changes every release, so the control looks it up too.
        assert COLLECTION_URL in validation["direct_sql"]
        assert f"sheet = '{SHEETS[table_id]}'" in validation["direct_sql"]
        assert f"FROM {table['ref']}" in validation["odd_sql"]
        assert "read_xlsx" not in validation["odd_sql"]


def test_latest_is_the_newest_pivot_release(tmp_path: Path) -> None:
    pages = [
        "/government/statistics/modern-slavery-nrm-and-dtn-statistics-year-to-june-2026",
        f"/government/statistics/modern-slavery-nrm-and-dtn-statistics-{RELEASE}",
        # Quarterly and end-of-year pages have only ODS tables and must not win, even when newer.
        "/government/statistics/modern-slavery-nrm-and-dtn-statistics-october-to-december-2026",
        "/government/statistics/modern-slavery-nrm-and-dtn-statistics-end-of-year-summary-2026",
        "/government/statistics/modern-slavery-nrm-cases-awaiting-a-conclusive-grounds-decision-dec-2026",
        "/government/statistics/national-referral-mechanism-statistics-uk-end-of-year-summary-2019",
    ]
    fixture = tmp_path / "collection.json"
    fixture.write_text(json.dumps({"links": {"documents": [{"base_path": page} for page in pages]}}), encoding="utf-8")
    release = _source()["release"]
    sql = release["latest"]["resolve_sql"]
    assert sql.count(COLLECTION_URL) == 1
    assert duckdb.connect().execute(sql.replace(COLLECTION_URL, str(fixture))).fetchall() == [(RELEASE,)]
    assert release["pinned"] == {"duckdb_setting": "homeoffice_modern_slavery_release", "example": RELEASE}


def test_latest_prefers_the_later_month_over_page_order(tmp_path: Path) -> None:
    pages = [
        "/government/statistics/modern-slavery-nrm-and-dtn-statistics-year-to-march-2027",
        f"/government/statistics/modern-slavery-nrm-and-dtn-statistics-{RELEASE}",
        "/government/statistics/modern-slavery-nrm-and-dtn-statistics-year-to-june-2026",
    ]
    fixture = tmp_path / "collection.json"
    fixture.write_text(json.dumps({"links": {"documents": [{"base_path": page} for page in pages]}}), encoding="utf-8")
    sql = _source()["release"]["latest"]["resolve_sql"].replace(COLLECTION_URL, str(fixture))
    assert duckdb.connect().execute(sql).fetchall() == [("year-to-march-2027",)]


def test_source_sql_is_allowed(tmp_path: Path) -> None:
    source = _source()
    for sql in (source["discovery"]["discover_sql"], source["release"]["latest"]["resolve_sql"]):
        assert sql.count(";") == 1
        assert not set(re.findall(r"[a-z0-9_]+", sql.lower())) & BLOCKED_TOKENS
    for path in _paths(tmp_path).values():
        assert ";" not in path
        assert not set(re.findall(r"[a-z0-9_]+", path.lower())) & BLOCKED_TOKENS


@pytest.mark.parametrize("table_id", SHEETS)
def test_facade_types_columns_and_drops_empty_sheet_rows(tmp_path: Path, table_id: str) -> None:
    table = _tables()[table_id]
    year_header, quarter_header, count_header = {
        "referrals": ("Year of Referral", "Year + Quarter of Referral", "NRM Referrals"),
        "reasonable_grounds_decisions": ("Year of RG Decision", "Year + Quarter of RG Decision", "NRM Referrals"),
        "conclusive_grounds_decisions": ("Year of CG Decision", "Year + Quarter of CG Decision", "NRM Referrals"),
        "duty_to_notify_reports": ("Year of DtN Report", "Year + Quarter of DtN Report", "DtN Reports"),
    }[table_id]
    rows = [{year_header: "2025", quarter_header: "2025 Q3", "Nationality": "Albanian", count_header: "1234"}, {}]
    result = _facade_over(tmp_path, table_id, rows)

    assert result.columns == list(table["columns_hint"])
    for column, column_type in zip(result.columns, map(str, result.types)):
        assert column_type == ("INTEGER" if column == "year" else "BIGINT" if column in COUNTS else "VARCHAR"), column
    [row] = result.fetchall()
    record = dict(zip(result.columns, row))
    assert (record["year"], record["quarter"], record["nationality"], row[-1]) == (2025, "2025 Q3", "Albanian", 1234)


def test_negative_reason_is_null_for_positive_decisions(tmp_path: Path) -> None:
    rows = [
        {"Year of RG Decision": "2026", "Year + Quarter of RG Decision": "2026 Q2", "RG decision": "Positive reasonable grounds",
         "Reason for negative RG decision": None, "NRM Referrals": "10"},
        {"Year of RG Decision": "2026", "Year + Quarter of RG Decision": "2026 Q2", "RG decision": "Negative reasonable grounds",
         "Reason for negative RG decision": "Not credible, Not met the definition", "NRM Referrals": "2"},
    ]
    result = _facade_over(tmp_path, "reasonable_grounds_decisions", rows)
    assert sorted(result.select("decision, negative_reason, decisions").fetchall()) == [
        ("Negative reasonable grounds", "Not credible, Not met the definition", 2),
        ("Positive reasonable grounds", None, 10),
    ]


def test_a_text_marker_in_a_count_fails_instead_of_becoming_null(tmp_path: Path) -> None:
    rows = [{"Year of Referral": "2025", "Year + Quarter of Referral": "2025 Q3", "NRM Referrals": "[c]"}]
    with pytest.raises(duckdb.ConversionException):
        _facade_over(tmp_path, "referrals", rows).fetchall()


def test_warnings_cover_the_easy_misreadings() -> None:
    warnings = {table_id: "\n".join(table["warnings"]) for table_id, table in _tables().items()}
    assert "A referral is a possible victim, not a confirmed one" in warnings["referrals"]
    assert "Do not divide decisions by referrals of the same period" in warnings["referrals"]
    assert "Exploitation types changed in 2019 Q4" in warnings["referrals"]
    assert "Dual nationalities were recorded as separate values from 2019 Q4" in warnings["referrals"]
    assert "available from 2016 Q2" in warnings["referrals"]
    for table_id in ("reasonable_grounds_decisions", "conclusive_grounds_decisions"):
        assert "when the decision was made, not when the person was referred" in warnings[table_id]
        assert "2026 Q2" in warnings[table_id]
    assert "confirmation that a person is a victim" in warnings["conclusive_grounds_decisions"]
    assert "Only adults" in warnings["duty_to_notify_reports"]
    for table_id in SHEETS:
        assert "do not add" in warnings[table_id].lower() or "do not divide" in warnings[table_id].lower()
        assert "Do not count rows" in warnings[table_id]
        assert f"SET VARIABLE homeoffice_modern_slavery_release = '{RELEASE}'" in warnings[table_id]
