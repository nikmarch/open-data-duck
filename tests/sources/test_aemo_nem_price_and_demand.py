from __future__ import annotations

import re
from datetime import datetime
from pathlib import Path

import duckdb

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "aemo.nem.price-and-demand"
REF = "odd.aemo.latest.price_and_demand"
URL = "https://www.aemo.com.au/aemo/data/nem/priceanddemand/PRICE_AND_DEMAND_{release}_{region}.csv"
REGIONS = ["NSW1", "QLD1", "SA1", "TAS1", "VIC1"]
COLUMNS = ["REGION", "SETTLEMENTDATE", "TOTALDEMAND", "RRP", "PERIODTYPE"]
# Native ValidateSourceControlledSql tokenizes on non-alphanumerics and rejects these.
BLOCKED_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
    "getvariable", "current_setting", "duckdb_settings", "duckdb_secrets",
}


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _table() -> dict:
    (table,) = _source()["tables"]
    return table


def _path(release: str) -> str:
    sql = _source()["discovery"]["discover_sql"].replace("{release}", release)
    ((name, reader, path),) = duckdb.connect().execute(sql).fetchall()
    assert (name, reader) == ("price_and_demand", "sql")
    return path


def test_licence_and_table() -> None:
    source = _source()
    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["categories"] == ["energy"]
    assert source["geography"] == [{"level": "country", "code": "AU"}]
    assert source["license_url"] == "https://www.aemo.com.au/privacy-and-legal-notices/copyright-permissions"
    assert source["attribution"].startswith("Source: Australian Energy Market Operator (AEMO)")
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["release"]["pinned"] == {"duckdb_setting": "aemo_nem_release", "example": "202511"}
    assert source["discovery"]["namespace"] == "odd.aemo.latest"
    assert _table()["ref"] == REF
    assert list(_table()["columns_hint"]) == COLUMNS
    for legacy_field in ("duckdb", "description", "homepage", "ai", "tags", "topics"):
        assert legacy_field not in source


def test_source_controlled_sql_passes_the_native_rules() -> None:
    source = _source()
    for sql in (source["discovery"]["discover_sql"], source["release"]["latest"]["resolve_sql"]):
        assert sql.count(";") == 1
        assert not set(re.findall(r"[A-Za-z0-9_]+", sql.lower())) & BLOCKED_TOKENS
    path = _path("202511")
    assert ";" not in path
    assert not set(re.findall(r"[A-Za-z0-9_]+", path.lower())) & BLOCKED_TOKENS
    assert len(duckdb.connect().extract_statements(path)) == 1


def test_facade_unions_the_five_regions_of_one_month() -> None:
    path = _path("202511")
    assert re.findall(r"'(https://[^']+)'", path) == [
        URL.format(release="202511", region=region) for region in REGIONS
    ]
    assert path.startswith("SELECT REGION, SETTLEMENTDATE, TOTALDEMAND, RRP, PERIODTYPE FROM read_csv([")
    assert path.endswith("], header = true)")


def test_tasmania_joins_the_facade_from_may_2005() -> None:
    for release, regions in (("199812", [r for r in REGIONS if r != "TAS1"]), ("200504", [r for r in REGIONS if r != "TAS1"]), ("200505", REGIONS)):
        urls = re.findall(r"'(https://[^']+)'", _path(release))
        assert urls == [URL.format(release=release, region=region) for region in regions], release


def test_facade_sql_keeps_the_published_columns_and_types(tmp_path: Path) -> None:
    rows = [
        "REGION,SETTLEMENTDATE,TOTALDEMAND,RRP,PERIODTYPE",
        "NSW1,2025/11/15 18:00:00,7954.55,90.54,TRADE",
        "NSW1,2025/11/15 18:05:00,8051.40,-12.00,TRADE",
    ]
    fixture = tmp_path / "PRICE_AND_DEMAND_202511_NSW1.csv"
    fixture.write_text("\r\n".join(rows) + "\r\n", encoding="utf-8")
    path = _path("202511")
    # One fixture stands in for all five region files.
    local = re.sub(r"\[[^\]]+\]", f"['{fixture.as_posix()}']", path)
    result = duckdb.connect().execute(local)
    assert [column[0] for column in result.description] == COLUMNS
    assert result.fetchall() == [
        ("NSW1", datetime(2025, 11, 15, 18, 0), 7954.55, 90.54, "TRADE"),
        ("NSW1", datetime(2025, 11, 15, 18, 5), 8051.4, -12.0, "TRADE"),
    ]


def test_latest_is_the_previous_calendar_month() -> None:
    resolve_sql = _source()["release"]["latest"]["resolve_sql"]
    assert "read_" not in resolve_sql, "latest needs no network call"
    for today, expected in (("2026-12-26", "202611"), ("2026-01-01", "202512"), ("2026-03-31", "202602")):
        sql = resolve_sql.replace("make_timestamp(epoch_us(now()))::DATE", f"DATE '{today}'")
        assert duckdb.connect().execute(sql).fetchall() == [(expected,)], today


def test_validation_pair_runs_the_same_query_on_both_sides() -> None:
    table = _table()
    (validation,) = table["validations"]
    direct_sql, odd_sql = validation["direct_sql"], validation["odd_sql"]
    assert validation["id"] == REF
    assert validation["source_release"] == "202511"
    assert validation["compare"] == "exact"
    assert URL.format(release="202511", region="NSW1") in direct_sql
    assert "SET VARIABLE aemo_nem_release = '202511';" in odd_sql
    assert f"FROM {REF}\n" in odd_sql
    assert direct_sql[direct_sql.rindex("WHERE ") :] == odd_sql[odd_sql.rindex("WHERE ") :]
