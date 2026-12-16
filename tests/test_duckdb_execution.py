from __future__ import annotations

import os
import re
from pathlib import Path

import duckdb
import pytest

from odd.registry import find_source, render_source_sql


REGISTRY_PATH = Path("registry/sources.yml")


def execute_duckdb_sql(sql: str) -> None:
    connection = duckdb.connect(":memory:")
    try:
        connection.execute(sql)
    finally:
        connection.close()


def test_rendered_validation_sql_executes_in_real_duckdb_for_simple_source(tmp_path: Path) -> None:
    registry_path = tmp_path / "sources.yml"
    registry_path.write_text(
        """
sources:
  - id: local.simple
    name: Local simple source
    status: candidate
    source_type: other
    authority: Local test
    license_url: https://example.com/license
    attribution: Local test fixture.
    tables:
      - id: rows
        ref: odd.local.latest.rows
        description: Local rows.
        validations:
          - id: odd.local.latest.rows
            direct_sql: |
              SELECT 1 AS ok;
            odd_sql: |
              SELECT 1 AS ok;
""".strip(),
        encoding="utf-8",
    )
    source = find_source(registry_path, "local.simple")

    assert source is not None
    execute_duckdb_sql(render_source_sql(source, validation=True))


def test_project_overture_source_does_not_depend_on_missing_community_extension() -> None:
    source = find_source(REGISTRY_PATH, "overture.maps.release")

    assert source is not None
    rendered_sql = render_source_sql(source).casefold()
    assert "install overture from community" not in rendered_sql
    assert "load overture" not in rendered_sql


def test_census_acs_array_of_arrays_fixture_flattens_to_named_columns(tmp_path: Path) -> None:
    fixture = tmp_path / "acs_profile_state.json"
    fixture.write_text(
        '[["NAME","DP05_0001E","state"],["Alabama","5028092","01"],["Alaska","733583","02"]]',
        encoding="utf-8",
    )
    connection = duckdb.connect(":memory:")
    try:
        rows = connection.execute(
            """
            SELECT row[1] AS NAME,
                   TRY_CAST(row[2] AS BIGINT) AS DP05_0001E,
                   row[3] AS state
            FROM read_json(?) AS t(row)
            WHERE row[1] <> 'NAME'
            ORDER BY state;
            """,
            [str(fixture)],
        ).fetchall()
        columns = [column[0] for column in connection.description]
    finally:
        connection.close()

    assert columns == ["NAME", "DP05_0001E", "state"]
    assert rows == [("Alabama", 5028092, "01"), ("Alaska", 733583, "02")]


def test_duckdb_dependency_is_available() -> None:
    connection = duckdb.connect(":memory:")
    try:
        assert connection.execute("SELECT 42").fetchone() == (42,)
    finally:
        connection.close()


@pytest.mark.skipif(
    os.environ.get("ODD_DUCKDB_NETWORK_TESTS") != "1",
    reason="set ODD_DUCKDB_NETWORK_TESTS=1 to install/load DuckDB extensions from remote repositories",
)
def test_real_duckdb_can_install_and_load_supported_extensions() -> None:
    connection = duckdb.connect(":memory:")
    try:
        for statement in (
            "INSTALL httpfs;",
            "LOAD httpfs;",
            "INSTALL spatial;",
            "LOAD spatial;",
            "INSTALL stac FROM community;",
            "LOAD stac;",
        ):
            connection.execute(statement)

        row = connection.execute(
            "SELECT count(*) FROM duckdb_functions() WHERE function_name = 'STAC_Collections'"
        ).fetchone()
        assert row is not None
        assert row[0] >= 1
    finally:
        connection.close()


@pytest.mark.skipif(
    os.environ.get("ODD_DUCKDB_NETWORK_TESTS") != "1",
    reason="set ODD_DUCKDB_NETWORK_TESTS=1 to resolve the latest Overture release from the public STAC catalog",
)
@pytest.mark.parametrize(
    ("source_id", "pattern"),
    [
        ("overture.maps.release", r"\d{4}-\d{2}-\d{2}\.\d+"),
        ("noaa.ncei.storm-events", r"20\d{2}"),
        ("aws.noaa-ghcn-daily", r"20\d{2}"),
        ("noaa.nclimgrid-epinoaa", r"20\d{4}"),
    ],
)
def test_latest_release_resolve_sql_returns_release_id(source_id: str, pattern: str) -> None:
    source = find_source(REGISTRY_PATH, source_id)

    assert source is not None
    connection = duckdb.connect(":memory:")
    try:
        row = connection.execute(source.release["latest"]["resolve_sql"]).fetchone()
    finally:
        connection.close()
    assert row is not None
    assert re.fullmatch(pattern, row[0]), row


@pytest.mark.skipif(
    os.environ.get("ODD_DUCKDB_NETWORK_TESTS") != "1",
    reason="set ODD_DUCKDB_NETWORK_TESTS=1 to discover latest tables from the public endpoints",
)
@pytest.mark.parametrize(
    ("source_id", "expected_names"),
    [
        ("overture.maps.release", {"building", "place", "segment", "address", "division"}),
        ("noaa.ncei.storm-events", {"storm_events_details", "storm_events_fatalities", "storm_events_locations"}),
        ("aws.noaa-ghcn-daily", {"ghcn_daily"}),
        ("noaa.nclimgrid-epinoaa", {"epinoaa_daily_county"}),
    ],
)
def test_discover_sql_lists_tables_for_latest_release(source_id: str, expected_names: set[str]) -> None:
    source = find_source(REGISTRY_PATH, source_id)

    assert source is not None
    connection = duckdb.connect(":memory:")
    try:
        release = connection.execute(source.release["latest"]["resolve_sql"]).fetchone()[0]
        discover_sql = source.discovery["discover_sql"].replace("{release}", release)
        cursor = connection.execute(discover_sql)
        columns = [column[0] for column in cursor.description]
        rows = cursor.fetchall()
    finally:
        connection.close()
    assert columns == ["name", "reader", "path"]
    names = {row[0] for row in rows}
    assert expected_names <= names, names
    assert all(row[1] in {"read_parquet", "read_csv", "read_csv_auto", "read_json", "st_read"} for row in rows)
    assert all(release in row[2] for row in rows), rows


@pytest.mark.skipif(
    os.environ.get("ODD_DUCKDB_NETWORK_TESTS") != "1",
    reason="set ODD_DUCKDB_NETWORK_TESTS=1 to probe data.cms.gov User-Agent handling",
)
def test_cms_host_accepts_odd_identifying_user_agent_only() -> None:
    """The upstream behaviour http.identify relies on: data.cms.gov rejects DuckDB's
    default agent and accepts an identifying agent that names a contact URL."""
    metastore = "https://data.cms.gov/provider-data/api/1/metastore/schemas/dataset/items/xubh-q36u"
    connection = duckdb.connect(":memory:")
    try:
        connection.execute("INSTALL httpfs; LOAD httpfs;")
        with pytest.raises(duckdb.Error, match="403"):
            connection.execute(f"SELECT count(*) FROM read_json('{metastore}')").fetchone()
        connection.execute(
            "CREATE TEMP SECRET odd_test_cms (TYPE http, "
            "EXTRA_HTTP_HEADERS MAP {'User-Agent': 'open-data-duck/dev (+https://github.com/nikmarch/open-data-duck)'}, "
            "SCOPE 'https://data.cms.gov/')"
        )
        row = connection.execute(f"SELECT identifier FROM read_json('{metastore}')").fetchone()
    finally:
        connection.close()
    assert row == ("xubh-q36u",)
