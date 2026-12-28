from __future__ import annotations

import json
from pathlib import Path

import duckdb
import pytest

from odd.registry import load_registry


def _source() -> dict:
    registry = load_registry(Path("registry/sources.yml"))
    return next(source for source in registry["sources"] if source["id"] == "fews_net.fdw.staple-food-prices")


def _discover(release: str) -> tuple:
    sql = _source()["discovery"]["discover_sql"].replace("{release}", release)
    rows = duckdb.connect().execute(sql).fetchall()
    assert len(rows) == 1
    return rows[0]


def test_source_keeps_the_credit_fews_net_asked_for() -> None:
    source = _source()
    # Licence answer on #1109: attribution is enough because ODD does not redistribute rows.
    assert "FEWS NET Data Warehouse" in source["attribution"]
    assert "source document as given per row" in source["attribution"]
    # Partner publishers are credited per row, so the column must stay visible.
    assert "source_document" in source["tables"][0]["columns_hint"]


def test_source_skips_the_head_probe() -> None:
    # The API answers HEAD with HTTP 500.
    assert _source()["discovery"]["force_download"] is True


@pytest.mark.parametrize(
    ("release", "window"),
    [
        ("x202512", "&start_date=2025-01-01&end_date=2025-12-31"),
        ("x202610", "&start_date=2025-11-01&end_date=2026-10-31"),
        ("x202402", "&start_date=2023-03-01&end_date=2024-02-29"),
    ],
)
def test_release_is_the_twelve_months_that_end_in_it(release: str, window: str) -> None:
    name, reader, path, layer, reader_options = _discover(release)
    assert (name, reader, layer) == ("market_prices", "read_csv", None)
    assert path.startswith("https://fdw.fews.net/api/marketpricefacts/?dataset=FEWS_NET_Staple_Food_Price_Data&format=csv")
    assert path.endswith(window)
    assert list(json.loads(reader_options)["columns"]) == list(_source()["tables"][0]["columns_hint"])


@pytest.mark.parametrize("release", ["x2025", "x202513", "202512", "latest"])
def test_other_releases_have_no_path(release: str) -> None:
    assert _discover(release)[2] is None


def test_latest_is_two_months_back() -> None:
    connection = duckdb.connect()
    release = connection.execute(_source()["release"]["latest"]["resolve_sql"]).fetchone()[0]
    expected = connection.execute(
        "SELECT 'x' || strftime((now() AT TIME ZONE 'UTC')::DATE - INTERVAL 2 MONTH, '%Y%m')"
    ).fetchone()[0]
    assert release == expected
