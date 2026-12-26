from __future__ import annotations

import re
from pathlib import Path

import duckdb

from odd.registry import load_registry
from odd.source_coverage import classify_source, load_plan, source_categories


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "bls.cpi.timeseries"
NAMESPACE = "odd.bls_cpi.latest"
HOST = "https://download.bls.gov/"
FILES = {
    "cpi_observations": "https://download.bls.gov/pub/time.series/cu/cu.data.0.Current",
    "cpi_series": "https://download.bls.gov/pub/time.series/cu/cu.series",
}
BLOCKED_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
    "getvariable", "current_setting", "duckdb_settings", "duckdb_secrets",
}
OBSERVATION_COLUMNS = ["series_id", "year", "period", "value", "footnote_codes"]
SERIES_COLUMNS = [
    "series_id", "area_code", "item_code", "seasonal", "periodicity_code", "base_code", "base_period",
    "series_title", "footnote_codes", "begin_year", "begin_period", "end_year", "end_period",
]


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _discovery_rows() -> dict[str, str]:
    discover_sql = _source()["discovery"]["discover_sql"]
    rows = duckdb.connect().execute(discover_sql.rstrip().rstrip(";")).fetchall()
    assert [(name, reader) for name, reader, _ in rows] == [("cpi_observations", "sql"), ("cpi_series", "sql")]
    return {name: path for name, _, path in rows}


def _tokens(sql: str) -> set[str]:
    return set(re.findall(r"[A-Za-z0-9_]+", sql.lower()))


def test_bls_cpi_is_a_queryable_public_domain_flat_file_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["authority"].startswith("U.S. Bureau of Labor Statistics (BLS), Consumer Price Index program")
    assert source["license_url"] == "https://www.bls.gov/opub/copyright-information.htm"
    assert "https://download.bls.gov/pub/time.series/cu/" in source["attribution"]
    assert "cannot vouch" in source["attribution"]
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert "auth" not in source
    assert source["release"]["latest"] == {"method": "static-url", "url": "https://download.bls.gov/pub/time.series/cu/"}
    assert source["discovery"]["namespace"] == NAMESPACE
    assert [table["id"] for table in source["tables"]] == ["cpi_observations", "cpi_series"]


def test_bls_cpi_opts_into_odd_http_identity_for_the_bls_download_host_only() -> None:
    """download.bls.gov returns 403 to DuckDB's default User-Agent and to any agent
    without a contact e-mail; the engine's http.identify sends ODD's own agent under
    this scope only. The direct controls mirror that agent: e-mail, no URL."""
    source = _source()

    assert source["http"] == {"identify": True, "scopes": [HOST]}
    for table in source["tables"]:
        direct_sql = table["validations"][0]["direct_sql"]
        assert "EXTRA_HTTP_HEADERS MAP {'User-Agent': 'open-data-duck/dev (nik@marchen.co)'}" in direct_sql
        assert f"SCOPE '{HOST}'" in direct_sql
        assert "github.com" not in direct_sql
        assert "User-Agent" in " ".join(table["validations"][0]["description"].split())


def test_bls_cpi_is_classified_as_us_national_economy_labor() -> None:
    plan = load_plan(Path("docs/source-coverage.yml"))
    assert classify_source(SOURCE_ID, source_categories(SOURCE_ID), plan.classify) == ("economy-labor", "us-national")


def test_bls_cpi_discovery_is_safe_source_controlled_sql() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]
    assert not _tokens(discover_sql) & BLOCKED_TOKENS
    assert discover_sql.count(";") == 0

    paths = _discovery_rows()
    for name, path in paths.items():
        assert ";" not in path
        assert not _tokens(path) & BLOCKED_TOKENS
        assert f"FROM read_csv('{FILES[name]}', delim = '\\t', header = true, all_varchar = true)" in path
    # The flat files right-pad series_id and value; the facade trims and casts.
    assert paths["cpi_observations"].startswith(
        "SELECT trim(series_id) AS series_id, CAST(year AS INTEGER) AS year, period, TRY_CAST(trim(value) AS DOUBLE) AS value, footnote_codes FROM"
    )
    assert paths["cpi_series"].startswith("SELECT trim(series_id) AS series_id, area_code, item_code, seasonal, ")


def test_bls_cpi_observations_facade_trims_and_casts_the_flat_file_columns() -> None:
    path = _discovery_rows()["cpi_observations"]
    sample = (
        "(VALUES ('CUUR0000SA0      ', '2025', 'M09', '     324.800', NULL),"
        " ('CUUR0000SA0      ', '2025', 'M10', '           -', 'X'),"
        " ('CUUR0000SA0      ', '2025', 'M13', '     322.100', NULL))"
        " AS t(series_id, year, period, value, footnote_codes)"
    )
    local_sql = path[: path.index("FROM read_csv(")] + "FROM " + sample
    con = duckdb.connect()
    described = {row[0]: row[1] for row in con.execute(f"DESCRIBE SELECT * FROM ({local_sql})").fetchall()}
    assert list(described) == OBSERVATION_COLUMNS
    assert (described["series_id"], described["year"], described["value"]) == ("VARCHAR", "INTEGER", "DOUBLE")

    rows = con.execute(f"SELECT * FROM ({local_sql}) WHERE period <> 'M13' ORDER BY period").fetchall()
    assert rows == [
        ("CUUR0000SA0", 2025, "M09", 324.8, None),
        ("CUUR0000SA0", 2025, "M10", None, "X"),
    ]


def test_bls_cpi_series_facade_keeps_every_register_column() -> None:
    path = _discovery_rows()["cpi_series"]
    sample = (
        "(VALUES ('CUUR0000SA0      ', '0000', 'SA0', 'U', 'R', 'S', '1982-84=100',"
        " 'All items in U.S. city average, all urban consumers, not seasonally adjusted', NULL, '1913', 'M01', '2026', 'M11'))"
        f" AS t({', '.join(SERIES_COLUMNS)})"
    )
    local_sql = path[: path.index("FROM read_csv(")] + "FROM " + sample
    con = duckdb.connect()
    columns = [row[0] for row in con.execute(f"DESCRIBE SELECT * FROM ({local_sql})").fetchall()]
    assert columns == SERIES_COLUMNS
    (row,) = con.execute(f"SELECT series_id, area_code, item_code, seasonal, begin_year FROM ({local_sql})").fetchall()
    assert row == ("CUUR0000SA0", "0000", "SA0", "U", "1913")


def test_bls_cpi_tables_have_matching_validation_pairs() -> None:
    source = _source()
    expected = {
        "cpi_observations": (["period"], 10, "WHERE series_id = 'CUUR0000SA0' AND year = 2025 AND period <> 'M13'"),
        "cpi_series": (["series_id"], 6, "WHERE area_code = '0000' AND seasonal = 'U' AND periodicity_code = 'R'"),
    }
    for table in source["tables"]:
        ref = f"{NAMESPACE}.{table['id']}"
        assert table["ref"] == ref
        assert table["rows_basis"] == "full"
        assert table["rows_estimate"] > 0
        (validation,) = table["validations"]
        order_by, limit, where = expected[table["id"]]
        assert validation["id"] == ref
        assert validation["release"] == "latest"
        assert validation["source_release_floats"] is True
        assert validation["compare"] == "exact"
        assert validation["order_by"] == order_by
        assert validation["limit"] == limit

        direct_sql = validation["direct_sql"]
        odd_sql = validation["odd_sql"]
        assert f"read_csv('{FILES[table['id']]}', delim = '\\t', header = true, all_varchar = true)" in direct_sql
        assert f"FROM {ref}\n" in odd_sql
        assert where in odd_sql
        assert "read_csv" not in odd_sql
        assert "SECRET" not in odd_sql
        tail = lambda sql: sql[sql.index("ORDER BY") :]
        assert tail(direct_sql) == tail(odd_sql)


def test_bls_cpi_observations_pair_downloads_whole_files_without_a_user_set() -> None:
    """cu.data.0.Current answers range requests with the whole 49 MB file. The direct control
    sets force_download itself; the facade gets it from discovery.force_download (#1434)."""
    observations, series = _source()["tables"]
    (validation,) = observations["validations"]
    assert _source()["discovery"]["force_download"] is True
    assert "SET force_download = true;" in validation["direct_sql"]
    assert "force_download" not in validation["odd_sql"]
    assert "force_download" not in " ".join(observations["warnings"])
    assert "downloads the whole" in " ".join(observations["warnings"])
    # cu.series is small and range-friendly; no forced download there.
    (series_validation,) = series["validations"]
    assert "force_download" not in series_validation["direct_sql"]
    assert "force_download" not in series_validation["odd_sql"]


def test_bls_cpi_warnings_cover_periods_nulls_and_overlap() -> None:
    observations, series = _source()["tables"]
    warnings = "\n".join(observations["warnings"])
    assert "M13" in warnings
    assert "1982-84=100" in warnings
    assert "NULL value rows are real gaps" in warnings
    assert "rewrites the file in place" in warnings
    assert "bls.series" in warnings and "fred.series-observations" in warnings
    assert "CUUR0000SA0" in observations["columns_hint"]["series_id"]
    assert "M13" in observations["columns_hint"]["period"]
    series_warnings = "\n".join(series["warnings"])
    assert "CPI-W" in series_warnings
    assert "cu.area" in series_warnings
