from __future__ import annotations

from pathlib import Path

import duckdb

from odd.registry import load_registry

# table id -> (StatBank table, PxWeb dimension codes)
TABLES = {
    "trade_by_country": ("IEXLAND.px", ["time", "transaction", "country", "quarter"]),
    "trade_balance_monthly": ("IEXBALMND.px", ["month", "transaction", "time"]),
}


def _source() -> dict:
    registry = load_registry(Path("registry/sources.yml"))
    return next(source for source in registry["sources"] if source["id"] == "stat_gl.trade")


def test_source_credits_statistics_greenland() -> None:
    source = _source()
    assert source["status"] == "candidate"
    assert source["geography"] == [{"level": "country", "code": "GL"}]
    # Licence decision on #1494: always credit the publisher and link its terms.
    assert "Statistics Greenland" in source["attribution"]
    assert source["license_url"].startswith("https://www.stat.gl/")
    assert [table["id"] for table in source["tables"]] == list(TABLES)


def test_discovery_reads_whole_tables() -> None:
    rows = duckdb.connect().execute(_source()["discovery"]["discover_sql"]).fetchall()
    assert [row[0] for row in rows] == list(TABLES)
    for name, reader, path in rows:
        px_table, dimensions = TABLES[name]
        assert reader == "sql"
        assert f"/{px_table}'" in path
        assert path.count('"filter":"all"') == len(dimensions)
        for code in dimensions:
            assert f'{{"code":"{code}","selection"' in path
