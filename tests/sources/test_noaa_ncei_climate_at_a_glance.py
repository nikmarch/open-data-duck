from __future__ import annotations

import datetime as dt
import re
from pathlib import Path

import duckdb
import pytest

from odd.registry import load_registry
from odd.source_coverage import classify_source, load_plan, source_categories

SOURCE_ID = "noaa.ncei.climate-at-a-glance"
TABLE_REF = "odd.noaa_cag.latest.global_monthly_anomalies"
PAGE = "https://www.ncei.noaa.gov/access/monitoring/climate-at-a-glance/global/time-series"
CSV_URL = PAGE + "/globe/tavg/land_ocean/1/0/1850-{release}/data.csv"
PREAMBLE = (
    '# Title: "Global Land and Ocean Average Temperature Departures"\n'
    "# Units: Degrees Celsius\n"
    "# Base Period: 1901-2000\n"
)
# Words the native source SQL policy rejects, also inside string literals.
BLOCKED_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
}  # fmt: skip


def _source() -> dict:
    registry = load_registry(Path("registry/sources.yml"))
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _release(tmp_path: Path, page: str) -> str | None:
    html = tmp_path / "page.html"
    html.write_text(page, encoding="utf-8")
    sql = _source()["release"]["latest"]["resolve_sql"]
    assert sql.count(f"'{PAGE}'") == 1
    return duckdb.connect().execute(sql.replace(PAGE, str(html))).fetchone()[0]


def _path(release: str) -> str:
    sql = _source()["discovery"]["discover_sql"].replace("{release}", release)
    ((name, reader, path),) = duckdb.connect().execute(sql).fetchall()
    assert (name, reader) == ("global_monthly_anomalies", "sql")
    return path


def _read(tmp_path: Path, text: str) -> duckdb.DuckDBPyConnection:
    csv = tmp_path / "data.csv"
    csv.write_text(text, encoding="utf-8")
    url = CSV_URL.format(release="2026")
    path = _path("2026")
    assert path.count(url) == 1
    return duckdb.connect().execute(path.replace(url, str(csv)))


def test_climate_at_a_glance_source_contract() -> None:
    source = _source()
    assert source["status"] == "candidate"
    assert source["geography"] == [{"level": "global"}]
    assert source["release"]["pinned"]["duckdb_setting"] == "noaa_cag_end_year"
    (table,) = source["tables"]
    assert table["ref"] == TABLE_REF
    (validation,) = table["validations"]
    assert validation["id"] == TABLE_REF
    assert f"FROM {TABLE_REF}\n" in validation["odd_sql"]
    warnings = " ".join(table["warnings"])
    assert "1901-2000" in warnings
    assert "1951-1980" in warnings


def test_climate_at_a_glance_sql_is_allowed() -> None:
    source = _source()
    for sql in (source["release"]["latest"]["resolve_sql"], source["discovery"]["discover_sql"], _path("2026")):
        assert not set(re.findall(r"[a-z0-9_]+", sql.lower())) & BLOCKED_TOKENS


@pytest.mark.parametrize(
    ("newest_month", "release"),
    [("202611", "2026"), ("202612", "2026"), ("202701", "2027")],
)
def test_climate_at_a_glance_release_is_the_year_of_the_newest_global_month(
    tmp_path: Path, newest_month: str, release: str
) -> None:
    # The national and precipitation dates can be ahead of the global temperature date.
    page = (
        '"minDates": {\n  "national": 189501,\n  "global": 185001,\n  "global-pcp": 197901\n},\n'
        '"maxDates": {\n  "national": 202801,\n'
        f'  "global": {newest_month},\n  "global-pcp": 202801\n}},\n"maxDate": 202801, "maxYear": 2028'
    )
    assert _release(tmp_path, page) == release


def test_climate_at_a_glance_release_is_null_when_the_page_changes(tmp_path: Path) -> None:
    assert _release(tmp_path, "<html>Down for maintenance</html>") is None


def test_climate_at_a_glance_reads_months(tmp_path: Path) -> None:
    result = _read(tmp_path, PREAMBLE + "Date,Departure from Average\n185001,-0.44\n202610,1.4\n202611,1.63\n")
    assert [column[0] for column in result.description] == list(_source()["tables"][0]["columns_hint"])
    assert result.fetchall() == [
        (dt.date(1850, 1, 1), 1850, 1, -0.44),
        (dt.date(2026, 10, 1), 2026, 10, 1.4),
        (dt.date(2026, 11, 1), 2026, 11, 1.63),
    ]


def test_climate_at_a_glance_fails_when_the_header_moves(tmp_path: Path) -> None:
    with pytest.raises(duckdb.Error):
        _read(tmp_path, PREAMBLE + "# Missing: -999\nDate,Departure from Average\n185001,-0.44\n185002,-0.14\n").fetchall()


def test_climate_at_a_glance_counts_as_global_coverage() -> None:
    plan = load_plan(Path("docs/source-coverage.yml"))
    _, region = classify_source(SOURCE_ID, source_categories(SOURCE_ID), plan.classify)
    assert region == "global"
