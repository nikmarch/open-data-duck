from __future__ import annotations

import re
from pathlib import Path

import duckdb
import pytest

from odd.registry import load_registry

SOURCE_ID = "cfpb.mortgage-performance"
NAMESPACE = "odd.cfpb_mortgage_performance.latest"
PAGE_URL = "https://www.consumerfinance.gov/data-research/mortgage-performance-trends/download-the-data/"
FILES_BASE = "https://files.consumerfinance.gov/data/mortgage-performance/downloads/"
TABLES = {
    "late_payments_by_state": ("State", ["region_type", "area_name", "fips_code"]),
    "late_payments_by_metro": ("MetroArea", ["region_type", "area_name", "cbsa_code"]),
    "late_payments_by_county": ("County", ["region_type", "state", "area_name", "fips_code"]),
}
STAGES = {"30-89DaysLate": "30-89", "90-plusDaysLate": "90+"}
# Words the native source SQL policy rejects, also inside string literals.
BLOCKED_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
    "getvariable", "current_setting", "duckdb_settings", "duckdb_secrets",
}  # fmt: skip


def _source() -> dict:
    registry = load_registry(Path("registry/sources.yml"))
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _table(table_id: str) -> dict:
    return next(table for table in _source()["tables"] if table["id"] == table_id)


def _paths(release: str = "2026-03") -> dict[str, str]:
    sql = _source()["discovery"]["discover_sql"].replace("{release}", release)
    rows = duckdb.connect().execute(sql).fetchall()
    assert [(name, reader) for name, reader, _ in rows] == [(table_id, "sql") for table_id in TABLES]
    return {name: path for name, _, path in rows}


def _csv(kind: str, stage: str, months: list[str], rows: list[list[str]], values: dict[str, list[str]]) -> str:
    """One upstream file as text: the area columns, one column per month, one decimal per cell."""
    header = {"State": ["RegionType", "Name", "FIPSCode"], "MetroArea": ["RegionType", "Name", "CBSACode"], "County": ["RegionType", "State", "Name", "FIPSCode"]}[kind]
    lines = [",".join(header + months)]
    for row in rows:
        lines.append(",".join(f'"{cell}"' if "," in cell else cell for cell in row + values[f"{row[-1]}/{stage}"]))
    return "\n".join(lines) + "\n"


def _read(tmp_path: Path, table_id: str, months: list[str], rows: list[list[str]], values: dict[str, list[str]], release: str = "2026-03") -> list[dict]:
    kind, _ = TABLES[table_id]
    sql = _paths(release)[table_id]
    for stage in STAGES:
        url = f"{FILES_BASE}{kind}MortgagesPercent-{stage}-thru-{release}.csv"
        assert sql.count(url) == 1
        fixture = tmp_path / f"{kind}-{stage}.csv"
        fixture.write_text(_csv(kind, stage, months, rows, values), encoding="utf-8")
        sql = sql.replace(url, str(fixture))
    result = duckdb.connect().execute(sql)
    names = [column[0] for column in result.description]
    assert names == list(_table(table_id)["columns_hint"])
    return sorted((dict(zip(names, row)) for row in result.fetchall()), key=lambda row: (row["area_name"], row["month"], row["days_late"]))


def test_source_metadata() -> None:
    source = _source()
    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["categories"] == ["property-housing", "finance-fiscal"]
    assert [area["code"] for area in source["geography"]] == ["US"]
    for part in ("Consumer Financial Protection Bureau", "public domain", "Changes:", "days_late"):
        assert part in source["attribution"]
    assert "National Mortgage Database" in source["authority"]
    assert source["license_url"].startswith("https://www.consumerfinance.gov/")
    assert source["requirements"]["duckdb_extensions"] == ["httpfs"]
    assert source["discovery"]["namespace"] == NAMESPACE
    assert [table["id"] for table in source["tables"]] == list(TABLES)


@pytest.mark.parametrize("table_id", list(TABLES))
def test_validation_pair_uses_the_facade(table_id: str) -> None:
    table = _table(table_id)
    [validation] = table["validations"]
    assert table["ref"] == validation["id"] == f"{NAMESPACE}.{table_id}"
    assert validation["compare"] == "exact"
    assert validation["source_release_floats"] is True
    # The file name carries the last month, so the control resolves it from the download page too.
    assert PAGE_URL in validation["direct_sql"]
    assert f"FROM {table['ref']}" in validation["odd_sql"]
    assert "read_csv" not in validation["odd_sql"]
    assert "read_text" not in validation["odd_sql"]


def test_release_is_the_newest_month_on_the_download_page(tmp_path: Path) -> None:
    release = _source()["release"]
    sql = release["latest"]["resolve_sql"]
    assert sql.count(PAGE_URL) == 1
    # Newer releases sit at the top of the page, older archived ones below, on three different hosts.
    page = tmp_path / "page.html"
    page.write_text(
        '<a href="https://files.consumerfinance.gov/data/mortgage-performance/downloads/StateMortgagesPercent-30-89DaysLate-thru-2026-03.csv">CSV</a>'
        '<a href="https://s3.amazonaws.com/files.consumerfinance.gov/data/mortgage-performance/downloads/CountyMortgagesPercent-90-plusDaysLate-thru-2024-06.csv">CSV</a>'
        '<a href="http://files.consumerfinance.gov.s3.amazonaws.com/data/mortgage-performance/downloads/MetroAreaMortgagesPercent-30-89DaysLate-thru-2017-03.csv">CSV</a>'
        '<a href="/data-research/mortgage-performance-trends/about-the-data/">About</a>',
        encoding="utf-8",
    )
    assert duckdb.connect().execute(sql.replace(PAGE_URL, str(page))).fetchall() == [("2026-03",)]
    assert release["pinned"] == {"duckdb_setting": "cfpb_mortgage_performance_release", "example": "2025-12"}


def test_source_sql_is_allowed() -> None:
    source = _source()
    paths = _paths("2025-12")
    for sql in (source["discovery"]["discover_sql"], source["release"]["latest"]["resolve_sql"]):
        assert sql.strip().count(";") == 1  # Single statement; the native validator strips only the trailing one.
    for path in paths.values():
        assert ";" not in path
        assert path.count(FILES_BASE) == 2
        assert "thru-2025-12.csv" in path
    for sql in (source["discovery"]["discover_sql"], source["release"]["latest"]["resolve_sql"], *paths.values()):
        assert not set(re.findall(r"[a-z0-9_]+", sql.lower())) & BLOCKED_TOKENS


MONTHS = ["2008-01", "2008-02", "2026-03"]


def test_state_file_becomes_one_row_per_area_month_and_stage(tmp_path: Path) -> None:
    rows = [["National", "United States", "-----"], ["State", "Alabama", "01"], ["State", "Florida", "12"]]
    values = {
        "-----/30-89DaysLate": ["3.6", "3.5", "1.8"],
        "-----/90-plusDaysLate": ["1.6", "1.7", "1.1"],
        "01/30-89DaysLate": ["5.0", "5.1", "2.5"],
        "01/90-plusDaysLate": ["1.5", "1.6", "0.9"],
        "12/30-89DaysLate": ["4.0", "4.1", "2.0"],
        "12/90-plusDaysLate": ["2.5", "2.7", "1.5"],
    }
    result = _read(tmp_path, "late_payments_by_state", MONTHS, rows, values)
    assert len(result) == 3 * 3 * 2
    assert {row["days_late"] for row in result} == {"30-89", "90+"}
    national = [row for row in result if row["region_type"] == "National"]
    assert {row["fips_code"] for row in national} == {None}
    assert {row["area_name"] for row in national} == {"United States"}
    alabama = [row for row in result if row["area_name"] == "Alabama"]
    assert {row["fips_code"] for row in alabama} == {"01"}  # Leading zero kept: text, not a number.
    assert [(str(row["month"]), row["days_late"], row["percent_late"]) for row in alabama] == [
        ("2008-01-01", "30-89", 5.0),
        ("2008-01-01", "90+", 1.5),
        ("2008-02-01", "30-89", 5.1),
        ("2008-02-01", "90+", 1.6),
        ("2026-03-01", "30-89", 2.5),
        ("2026-03-01", "90+", 0.9),
    ]
    assert isinstance(alabama[0]["percent_late"], float)
    assert type(alabama[0]["month"]).__name__ == "date"


def test_metro_file_keeps_non_metro_codes_and_nulls_the_national_code(tmp_path: Path) -> None:
    rows = [["National", "United States", "-----"], ["MetroArea", "Miami-Fort Lauderdale-West Palm Beach, FL", "33100"], ["NonMetroArea", "Texas", "48-non"]]
    values = {
        "-----/30-89DaysLate": ["3.6", "3.5", "1.8"],
        "-----/90-plusDaysLate": ["1.6", "1.7", "1.1"],
        "33100/30-89DaysLate": ["4.7", "4.8", "2.1"],
        "33100/90-plusDaysLate": ["11.5", "11.6", "1.3"],
        "48-non/30-89DaysLate": ["5.5", "5.6", "3.0"],
        "48-non/90-plusDaysLate": ["1.2", "1.3", "0.8"],
    }
    result = _read(tmp_path, "late_payments_by_metro", MONTHS, rows, values)
    assert len(result) == 18
    by_type = {row["region_type"]: row for row in result if row["month"].isoformat() == "2008-01-01" and row["days_late"] == "90+"}
    assert by_type["National"]["cbsa_code"] is None
    assert (by_type["MetroArea"]["cbsa_code"], by_type["MetroArea"]["percent_late"]) == ("33100", 11.5)
    assert (by_type["NonMetroArea"]["area_name"], by_type["NonMetroArea"]["cbsa_code"]) == ("Texas", "48-non")


def test_county_file_keeps_the_state_and_the_leading_zero(tmp_path: Path) -> None:
    rows = [["National", "", "United States", "-----"], ["County", "CA", "Los Angeles County", "06037"], ["County", "CT", "Capitol Planning Region", "09110"]]
    values = {
        "-----/30-89DaysLate": ["3.6", "3.5", "1.8"],
        "-----/90-plusDaysLate": ["1.6", "1.7", "1.1"],
        "06037/30-89DaysLate": ["3.7", "3.8", "1.1"],
        "06037/90-plusDaysLate": ["8.0", "8.1", "0.7"],
        "09110/30-89DaysLate": ["2.0", "2.1", "0.0"],
        "09110/90-plusDaysLate": ["1.0", "1.1", "0.5"],
    }
    result = _read(tmp_path, "late_payments_by_county", MONTHS, rows, values)
    assert len(result) == 18
    national = [row for row in result if row["region_type"] == "National"]
    assert {(row["state"], row["fips_code"]) for row in national} == {(None, None)}
    la = [row for row in result if row["fips_code"] == "06037"]
    assert {(row["state"], row["area_name"]) for row in la} == {("CA", "Los Angeles County")}
    ct = [row for row in result if row["area_name"] == "Capitol Planning Region" and row["month"].isoformat() == "2026-03-01"]
    assert [(row["state"], row["fips_code"], row["days_late"], row["percent_late"]) for row in ct] == [("CT", "09110", "30-89", 0.0), ("CT", "09110", "90+", 0.5)]


def test_month_columns_are_matched_by_pattern_so_a_new_month_needs_no_change(tmp_path: Path) -> None:
    months = ["2008-01", "2026-03", "2026-04", "2026-05", "2026-06"]
    rows = [["State", "Florida", "12"]]
    values = {"12/30-89DaysLate": ["4.0", "2.0", "2.1", "2.2", "2.3"], "12/90-plusDaysLate": ["2.5", "1.5", "1.4", "1.3", "1.2"]}
    result = _read(tmp_path, "late_payments_by_state", months, rows, values, release="2026-06")
    assert [str(row["month"]) for row in result if row["days_late"] == "90+"] == ["2008-01-01", "2026-03-01", "2026-04-01", "2026-05-01", "2026-06-01"]
    assert [row["percent_late"] for row in result if row["days_late"] == "90+"] == [2.5, 1.5, 1.4, 1.3, 1.2]


def test_warnings_cover_pitfalls() -> None:
    for table_id in TABLES:
        warnings = " ".join(_table(table_id)["warnings"])
        for part in ("percents of outstanding mortgages", "do not overlap", "revised", "forbearance"):
            assert part in warnings, (table_id, part)
    assert "1,000 mortgages" in " ".join(_table("late_payments_by_metro")["warnings"])
    county = " ".join(_table("late_payments_by_county")["warnings"])
    for part in ("1,000 mortgages", "Connecticut", "planning regions", "fips_code as text", "repeat across states"):
        assert part in county
    assert "Filter it out" in " ".join(_table("late_payments_by_state")["warnings"])
