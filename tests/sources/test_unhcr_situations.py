from __future__ import annotations

import datetime
import re
from pathlib import Path

import duckdb
import pytest

from odd.registry import load_registry

SOURCE_ID = "unhcr.situations"
NAMESPACE = "odd.unhcr_situations.latest"
CSV_URL = (
    "https://data.humdata.org/dataset/e6320d49-1944-4c80-ad9c-ab83e4239267/resource/"
    "a1dc9602-b522-4966-bb59-f4a44d238dd1/download/unhcr-situations.csv"
)
HEADER = "Country,ISO3,Country of Origin,ISO3 of Origin,Population type,Source,Date,Individuals"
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


def _path() -> str:
    [(name, reader, path)] = duckdb.connect().execute(_source()["discovery"]["discover_sql"]).fetchall()
    assert (name, reader) == ("population_by_origin", "sql")
    return path


def _facade(tmp_path: Path, *lines: str) -> duckdb.DuckDBPyConnection:
    """Run the facade SQL on a small CSV and expose it as the view `facade`."""
    fixture = tmp_path / "situations.csv"
    fixture.write_bytes("\r\n".join([HEADER, *lines, ""]).encode())
    path = _path()
    assert path.count(CSV_URL) == 1
    connection = duckdb.connect()
    connection.execute(f"CREATE VIEW facade AS {path.replace(CSV_URL, str(fixture))}")
    return connection


def test_source_metadata() -> None:
    source = _source()
    assert source["status"] == "candidate"
    assert source["source_type"] == "ckan"
    assert source["categories"][0] == "conflict-humanitarian"
    assert source["license_url"] == "https://creativecommons.org/licenses/by/3.0/igo/legalcode"
    for part in ("UNHCR", "HDX", "CC BY-IGO", "Changes:"):
        assert part in source["attribution"]
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["release"]["latest"]["url"] == CSV_URL
    assert source["discovery"]["namespace"] == NAMESPACE


def test_geography_is_the_host_countries() -> None:
    areas = _source()["geography"]
    assert {area["level"] for area in areas} == {"country"}
    codes = [area["code"] for area in areas]
    assert len(codes) == len(set(codes)) == 33
    assert {"TD", "SS", "UG", "SD", "ET"} <= set(codes)


def test_discovery_is_safe_source_controlled_sql() -> None:
    path = _path()
    for sql in (_source()["discovery"]["discover_sql"], path):
        assert not set(re.findall(r"[a-z0-9_]+", sql.lower())) & BLOCKED_TOKENS
    assert ";" not in path
    # Only the stable HDX address, never the signed S3 address it redirects to.
    assert f"read_csv('{CSV_URL}', header = true, all_varchar = true)" in path


def test_rows_are_typed(tmp_path: Path) -> None:
    connection = _facade(
        tmp_path,
        'Chad,TCD,Sudan,SDN,Refugees,"Government, UNHCR",2026-12-21,1384736',
        'Angola,AGO,Others,,Asylum-Seekers,"Government, UNHCR",2025-04-30,0',
    )
    result = connection.execute("FROM facade ORDER BY date DESC")
    assert [column[0] for column in result.description] == list(_table()["columns_hint"])
    assert result.fetchall() == [
        (datetime.date(2026, 12, 21), "Chad", "TCD", "Sudan", "SDN", "Refugees", 1384736, "Government, UNHCR"),
        (datetime.date(2025, 4, 30), "Angola", "AGO", "Others", None, "Asylum-Seekers", 0, "Government, UNHCR"),
    ]
    types = dict(connection.execute("SELECT column_name, column_type FROM (DESCRIBE facade)").fetchall())
    assert (types["date"], types["people"]) == ("DATE", "BIGINT")


def test_an_unknown_marker_fails_instead_of_becoming_null(tmp_path: Path) -> None:
    connection = _facade(tmp_path, "Chad,TCD,Sudan,SDN,Refugees,UNHCR,2026-12-21,n/a")
    with pytest.raises(duckdb.ConversionException):
        connection.execute("FROM facade").fetchall()


def test_recommended_grouping_handles_conflicts_repeats_and_mixed_dates(tmp_path: Path) -> None:
    connection = _facade(
        tmp_path,
        # Two different counts for one day.
        "Chad,TCD,Sudan,SDN,Refugees,UNHCR,2026-11-02,1425743",
        "Chad,TCD,Sudan,SDN,Refugees,UNHCR,2026-11-02,1370448",
        # An older date for another origin of the same host.
        "Chad,TCD,Nigeria,NGA,Refugees,UNHCR,2026-10-31,22592",
        "Chad,TCD,Nigeria,NGA,Refugees,UNHCR,2026-08-31,22080",
        # One count repeated under two spellings.
        "Nigeria,NGA,Turkey,TUR,Refugees,UNHCR,2025-06-01,446",
        "Nigeria,NGA,Türkiye,TUR,Refugees,UNHCR,2025-06-01,446",
        # Two groups without a code must stay apart.
        "Nigeria,NGA,Others,,Refugees,UNHCR,2025-06-01,10",
        "Nigeria,NGA,Various,,Refugees,UNHCR,2025-06-01,20",
    )
    rows = connection.execute(
        """
        SELECT country_iso3, coalesce(origin_iso3, origin) AS origin_key, CAST(date AS VARCHAR), min(people), max(people)
        FROM facade
        GROUP BY date, country_iso3, coalesce(origin_iso3, origin), population_type
        QUALIFY date = max(date) OVER (PARTITION BY country_iso3, coalesce(origin_iso3, origin), population_type)
        ORDER BY country_iso3, origin_key
        """
    ).fetchall()
    assert rows == [
        ("NGA", "Others", "2025-06-01", 10, 10),
        ("NGA", "TUR", "2025-06-01", 446, 446),
        ("NGA", "Various", "2025-06-01", 20, 20),
        ("TCD", "NGA", "2026-10-31", 22592, 22592),
        ("TCD", "SDN", "2026-11-02", 1370448, 1425743),
    ]


def test_validation_pair_uses_facade() -> None:
    table = _table()
    [validation] = table["validations"]
    assert table["ref"] == validation["id"] == f"{NAMESPACE}.population_by_origin"
    assert validation["compare"] == "exact"
    assert validation["source_release_floats"] is True
    assert CSV_URL in validation["direct_sql"]
    assert f"FROM {table['ref']}" in validation["odd_sql"]
    assert "read_csv" not in validation["odd_sql"]


def test_warnings_cover_pitfalls() -> None:
    warnings = " ".join(_table()["warnings"])
    for part in (
        "Never add dates together",
        "does not say which is right",
        "coalesce(origin_iso3, origin)",
        "not for each host",
        "country_iso3 IS DISTINCT FROM origin_iso3",
        "not worldwide",
        "odd.unhcr.latest.population",
    ):
        assert part in warnings
