from __future__ import annotations

import json
import re
from pathlib import Path

import duckdb

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "hdx_hapi.national_risk"
NAMESPACE = "odd.hdx_hapi.latest"
CSV_URL = (
    "https://data.humdata.org/dataset/856c326d-748c-43c2-89e4-8b25098a7340/resource/"
    "0af14f51-8db7-4131-87c9-30479054e629/download/hdx_hapi_national_risk_global.csv"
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


def test_hdx_hapi_national_risk_is_a_cc_by_rolling_global_csv_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "ckan"
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert "CC BY" in source["attribution"]
    assert "INFORM" in source["attribution"]
    assert source["release"]["latest"]["url"] == CSV_URL
    assert source["discovery"]["namespace"] == NAMESPACE
    assert [table["id"] for table in source["tables"]] == ["national_risk"]
    for legacy_field in ("duckdb", "description", "homepage", "ai", "tags", "topics"):
        assert legacy_field not in source


def test_hdx_hapi_national_risk_validation_pair_reads_the_same_csv_as_the_facade() -> None:
    [table] = _source()["tables"]
    [validation] = table["validations"]
    options = json.loads(_discovery_rows()[0][4])

    assert table["ref"] == f"{NAMESPACE}.national_risk"
    assert validation["id"] == table["ref"]
    assert validation["release"] == "latest"
    assert validation["compare"] == "exact"
    assert validation["order_by"] == ["location_code"]
    assert f"'{CSV_URL}'" in validation["direct_sql"]
    assert f"FROM {table['ref']}" in validation["odd_sql"]
    assert "read_csv" not in validation["odd_sql"]
    for sql in (validation["direct_sql"], validation["odd_sql"]):
        assert "WHERE location_code IN ('AFG', 'SDN', 'UKR')" in sql
        assert "ORDER BY location_code" in sql
    for column, column_type in options["columns"].items():
        assert f"'{column}': '{column_type}'" in validation["direct_sql"]


def test_hdx_hapi_national_risk_discovery_row_is_safe_and_pins_columns() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]

    tokens = set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower()))
    assert not tokens & BLOCKED_TOKENS
    assert discover_sql.count(";") == 1

    [(name, reader, path, layer, reader_options)] = _discovery_rows()
    assert (name, reader, path, layer) == ("national_risk", "read_csv", CSV_URL, None)
    # Never store the short-lived signed S3 redirect target.
    assert "amazonaws" not in discover_sql
    options = json.loads(reader_options)
    assert options["header"] is True
    columns = options["columns"]
    assert len(columns) == 13
    assert (columns["has_hrp"], columns["in_gho"]) == ("BOOLEAN", "BOOLEAN")
    assert (columns["risk_class"], columns["global_rank"]) == ("INTEGER", "INTEGER")
    for score in ("overall_risk", "hazard_exposure_risk", "vulnerability_risk", "coping_capacity_risk"):
        assert columns[score] == "DOUBLE"
    assert (columns["reference_period_start"], columns["reference_period_end"]) == ("DATE", "DATE")


def test_hdx_hapi_national_risk_reader_options_parse_true_false_booleans(tmp_path: Path) -> None:
    options = json.loads(_discovery_rows()[0][4])
    # The upstream file uses CRLF line endings and True/False booleans.
    header = ",".join(options["columns"])
    rows = [
        "AFG,True,True,5,7,7.8,7.6,8.3,7.4,0.0784313725490196,0.4,2025-01-01,2025-12-31",
        "ALB,False,False,2,126,2.9,3.5,2.1,3.3,0.09803921568627451,0.38,2025-01-01,2025-12-31",
    ]
    path = tmp_path / "national_risk.csv"
    path.write_text(header + "\r\n" + "\r\n".join(rows) + "\r\n", encoding="utf-8")
    columns_sql = "{" + ", ".join(f"'{k}': '{v}'" for k, v in options["columns"].items()) + "}"
    result = duckdb.connect().execute(
        f"SELECT location_code, has_hrp, risk_class, overall_risk, coping_capacity_risk, reference_period_start "
        f"FROM read_csv('{path}', header = true, columns = {columns_sql}) ORDER BY location_code"
    ).fetchall()
    assert [row[:5] for row in result] == [
        ("AFG", True, 5, 7.8, 7.4),
        ("ALB", False, 2, 2.9, 3.3),
    ]
    assert str(result[0][5]) == "2025-01-01"


def test_hdx_hapi_national_risk_columns_hint_matches_reader_and_warns_about_pitfalls() -> None:
    [table] = _source()["tables"]
    columns = json.loads(_discovery_rows()[0][4])["columns"]

    assert list(table["columns_hint"]) == list(columns)
    warnings = "\n".join(table["warnings"]).casefold()
    assert "do not sum" in warnings
    assert "lack of coping capacity" in warnings
    assert "fraction 0-1" in warnings
    assert "no history" in warnings
    assert "signed s3" in warnings
