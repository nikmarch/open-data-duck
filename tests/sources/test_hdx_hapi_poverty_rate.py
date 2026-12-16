from __future__ import annotations

import json
import re
from pathlib import Path

import duckdb

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "hdx_hapi.poverty_rate"
NAMESPACE = "odd.hdx_hapi.latest"
CSV_URL = (
    "https://data.humdata.org/dataset/5308e99f-5e32-4bdf-a1ff-7b140326293d/resource/"
    "66fbe38c-ebb9-40dc-8866-fe2e977a1b1a/download/hdx_hapi_poverty_rate_global.csv"
)
BLOCKED_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
    "getvariable", "current_setting", "duckdb_settings", "duckdb_secrets",
}


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _discovery_rows() -> list[tuple]:
    discover_sql = _source()["discovery"]["discover_sql"]
    return duckdb.connect().execute(discover_sql.rstrip().rstrip(";")).fetchall()


def test_hdx_hapi_poverty_rate_is_a_cc0_rolling_global_csv_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "ckan"
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert "publicdomain/zero" in source["license_url"]
    assert "CC0" in source["attribution"]
    assert "OPHI" in source["attribution"]
    assert source["release"]["latest"]["url"] == CSV_URL
    assert source["discovery"]["namespace"] == NAMESPACE
    assert [table["id"] for table in source["tables"]] == ["poverty_rate"]
    for legacy_field in ("duckdb", "description", "homepage", "ai", "tags", "topics"):
        assert legacy_field not in source


def test_hdx_hapi_poverty_rate_validation_pair_reads_the_same_csv_as_the_facade() -> None:
    [table] = _source()["tables"]
    [validation] = table["validations"]
    options = json.loads(_discovery_rows()[0][4])

    assert table["ref"] == f"{NAMESPACE}.poverty_rate"
    assert validation["id"] == table["ref"]
    assert validation["release"] == "latest"
    assert validation["compare"] == "exact"
    assert validation["order_by"] == ["admin1_code", "reference_period_end"]
    assert f"'{CSV_URL}'" in validation["direct_sql"]
    assert f"FROM {table['ref']}" in validation["odd_sql"]
    assert "read_csv" not in validation["odd_sql"]
    for sql in (validation["direct_sql"], validation["odd_sql"]):
        assert "WHERE location_code = 'NGA' AND admin_level = 1 AND admin1_code IN ('NG025', 'NG037')" in sql
        assert "ORDER BY admin1_code, reference_period_end" in sql
    for column, column_type in options["columns"].items():
        assert f"'{column}': '{column_type}'" in validation["direct_sql"]


def test_hdx_hapi_poverty_rate_discovery_row_is_safe_and_pins_columns() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]

    tokens = set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower()))
    assert not tokens & BLOCKED_TOKENS
    assert discover_sql.count(";") == 1

    [(name, reader, path, layer, reader_options)] = _discovery_rows()
    assert (name, reader, path, layer) == ("poverty_rate", "read_csv", CSV_URL, None)
    # Never store the short-lived signed S3 redirect target.
    assert "amazonaws" not in discover_sql
    options = json.loads(reader_options)
    assert options["header"] is True
    columns = options["columns"]
    assert len(columns) == 16
    assert (columns["has_hrp"], columns["in_gho"]) == ("VARCHAR", "VARCHAR")
    assert columns["admin_level"] == "INTEGER"
    for metric in ("mpi", "headcount_ratio", "intensity_of_deprivation", "vulnerable_to_poverty", "in_severe_poverty"):
        assert columns[metric] == "DOUBLE"
    assert (columns["reference_period_start"], columns["reference_period_end"]) == ("DATE", "DATE")


def test_hdx_hapi_poverty_rate_reader_options_parse_upstream_rows(tmp_path: Path) -> None:
    options = json.loads(_discovery_rows()[0][4])
    # The upstream file uses CRLF line endings, Y/N flags, empty admin-1 fields on
    # national rows, and timezone-suffixed timestamps in the period columns.
    header = ",".join(options["columns"])
    rows = [
        "AFG,Y,Y,,,,0,0.234,46.94,49.91,27.38,20.80,2015-01-01 00:00:00+00:00,2016-12-31 00:00:00+00:00,"
        "42b16840-3a56-4a20-9314-7aa171f1136c,7c131db3-a172-4280-b37a-85f678192fbe",
        "NGA,Y,Y,Zamfara,NG037,Zamfara,1,0.434,75.75,57.30,13.10,53.30,2024-01-01 00:00:00+00:00,2024-12-31 00:00:00+00:00,"
        "42b16840-3a56-4a20-9314-7aa171f1136c,ef20310e-2821-4aa9-98a8-1950f45f10d0",
    ]
    path = tmp_path / "poverty_rate.csv"
    path.write_text(header + "\r\n" + "\r\n".join(rows) + "\r\n", encoding="utf-8")
    columns_sql = "{" + ", ".join(f"'{k}': '{v}'" for k, v in options["columns"].items()) + "}"
    result = duckdb.connect().execute(
        f"SELECT location_code, has_hrp, admin1_code, admin_level, mpi, in_severe_poverty, reference_period_end "
        f"FROM read_csv('{path}', header = true, columns = {columns_sql}) ORDER BY location_code"
    ).fetchall()
    assert [row[:6] for row in result] == [
        ("AFG", "Y", None, 0, 0.234, 20.8),
        ("NGA", "Y", "NG037", 1, 0.434, 53.3),
    ]
    assert [str(row[6]) for row in result] == ["2016-12-31", "2024-12-31"]


def test_hdx_hapi_poverty_rate_columns_hint_matches_reader_and_warns_about_pitfalls() -> None:
    [table] = _source()["tables"]
    columns = json.loads(_discovery_rows()[0][4])["columns"]

    assert list(table["columns_hint"]) == list(columns)
    warnings = "\n".join(table["warnings"]).casefold()
    assert "admin_level" in warnings
    assert "double count" in warnings
    assert "provider_admin1_name" in warnings
    assert "not a unique key" in warnings
    assert "same-year" in warnings
    assert "do not sum" in warnings
    assert "signed s3" in warnings
