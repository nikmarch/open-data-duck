from __future__ import annotations

import re
from datetime import date
from pathlib import Path

import duckdb

from odd.registry import load_registry


SOURCE_ID = "cer.pipelines.throughput-capacity"
BASE_URL = "https://www.cer-rec.gc.ca/open/energy/throughput-capacity/"
GAS = {"alliance", "brunswick", "foothills", "mnp", "ngtl", "suffield", "tcpl-mainline", "tqm", "westcoast"}
OIL = {
    "cochin", "enbridge-line9", "enbridge-mainline", "keystone", "montreal", "norman-wells",
    "southern-lights", "trans-mountain", "trans-northern", "westspur",
}  # fmt: skip
BLOCKED_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
    "getvariable", "current_setting", "duckdb_settings", "duckdb_secrets",
}  # fmt: skip

GAS_HEADER = (
    "\ufeffDate,Day,Month,Year,Company,Pipeline,Key Point,Latitude,Longitude,Direction Of Flow,Trade Type,"
    "Capacity (1000 m3/d),Throughput (1000 m3/d),Throughput (GJ/d)\r\n"
)
OIL_HEADER = (
    "\ufeffDate,Month,Year,Company,Pipeline,Key Point,Latitude,Longitude,Direction Of Flow,Trade Type,Product,"
    "Throughput (1000 m3/d),{}Nameplate Capacity (1000 m3/d),Available Capacity (1000 m3/d),Reason For Variance\r\n"
)
COMMITTED = "Committed Volumes (1000 m3/d),Uncommitted Volumes (1000 m3/d),"


def _source() -> dict:
    registry = load_registry(Path("registry/sources.yml"))
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _table(table_id: str) -> dict:
    return next(table for table in _source()["tables"] if table["id"] == table_id)


def _readers() -> dict[str, str]:
    rows = duckdb.connect().execute(_source()["discovery"]["discover_sql"]).fetchall()
    assert all(row[1] == "sql" for row in rows)
    return {row[0]: row[2] for row in rows}


def _read_local(table_id: str, files: dict[str, str], tmp_path: Path) -> tuple[list[str], list[tuple]]:
    """Run the facade SQL with its URL list replaced by local sample files."""
    paths = []
    for name, text in files.items():
        path = tmp_path / name
        path.write_bytes(text.encode("utf-8"))
        paths.append(str(path))
    sql, count = re.subn(r"read_csv\(\[.*?\]", lambda _: f"read_csv({paths!r}", _readers()[table_id], flags=re.DOTALL)
    assert count == 1
    result = duckdb.connect().execute(f"SELECT * FROM ({sql}) ORDER BY pipeline, date, key_point")
    return [column[0] for column in result.description], result.fetchall()


def test_tables_read_every_english_pipeline_file() -> None:
    readers = _readers()
    assert list(readers) == [table["id"] for table in _source()["tables"]]
    for table_id, slugs in (("gas_pipeline_throughput", GAS), ("oil_pipeline_throughput", OIL)):
        urls = re.findall(r"https://[^']+", readers[table_id])
        assert sorted(urls) == sorted(f"{BASE_URL}{slug}-throughput-and-capacity.csv" for slug in slugs)


def test_discover_sql_has_no_blocked_tokens() -> None:
    sql = _source()["discovery"]["discover_sql"]
    assert not set(re.findall(r"[a-z0-9_]+", sql.lower())) & BLOCKED_TOKENS
    assert sql.count(";") == 1


def test_gas_reader_cleans_line_breaks_and_longitude_sign(tmp_path: Path) -> None:
    columns, rows = _read_local(
        "gas_pipeline_throughput",
        {
            "suffield.csv": GAS_HEADER
            + '2018-01-01,1,1,2018,Campus,Suffield pipeline,North,50.701,"110.481\r\n",east,intracanada,5380.0,1210.0,44769.0\r\n',
            "tcpl.csv": GAS_HEADER
            + '2006-01-01,1,1,2006,TCPL,"TC Mainline\r\n",Chippawa,43.0046,-79.0546,east,export,,6887.81,263458.7\r\n',
        },
        tmp_path,
    )
    assert columns == list(_table("gas_pipeline_throughput")["columns_hint"])
    assert rows == [
        (date(2018, 1, 1), "Campus", "Suffield pipeline", "North", 50.701, -110.481, "east", "intracanada", 5380.0, 1210.0, 44769.0),
        (date(2006, 1, 1), "TCPL", "TC Mainline", "Chippawa", 43.0046, -79.0546, "east", "export", None, 6887.81, 263458.7),
    ]


def test_oil_reader_merges_layouts_and_drops_rows_without_values(tmp_path: Path) -> None:
    columns, rows = _read_local(
        "oil_pipeline_throughput",
        {
            "enbridge.csv": OIL_HEADER.format("")
            + '2026-08-01,8,2026,Enbridge,"Mainline\r\n",Into-Sarnia,42.953,-82.372,east,import,foreign light,13.7,165.0,165.357,A\r\n'
            + '2026-08-01,8,2026,Enbridge,"Mainline\r\n",system,,,,,,,,,\r\n',
            "tm.csv": OIL_HEADER.format(COMMITTED)
            + "2026-08-01,8,2026,TMP,Trans Mountain pipeline,system,,,,,total,,117.6,16.3,,143.0,Maintenance\r\n",
        },
        tmp_path,
    )
    assert columns == list(_table("oil_pipeline_throughput")["columns_hint"])
    assert rows == [
        (date(2026, 8, 1), "Enbridge", "Mainline", "Into-Sarnia", 42.953, -82.372, "east", "import",
         "foreign light", 13.7, 165.0, 165.357, None, None, "A"),
        (date(2026, 8, 1), "TMP", "Trans Mountain pipeline", "system", None, None, None, None,
         "total", None, None, 143.0, 117.6, 16.3, "Maintenance"),
    ]  # fmt: skip
