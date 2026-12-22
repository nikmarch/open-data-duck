from __future__ import annotations

import datetime
import re
from pathlib import Path

import duckdb

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "ons.mm23"
NAMESPACE = "odd.ons_mm23.latest"
TABLE_ID = "series_observations"
REF = f"{NAMESPACE}.{TABLE_ID}"
URL = "https://www.ons.gov.uk/file?uri=/economy/inflationandpriceindices/datasets/consumerpriceindices/current/mm23.csv"
READER_CALL = f"read_csv('{URL}', header = false, all_varchar = true, sample_size = -1, names = ['label'])"
COLUMNS = ["cdid", "title", "unit", "release_date", "period", "period_type", "period_start", "value"]
TYPES = ["VARCHAR", "VARCHAR", "VARCHAR", "DATE", "VARCHAR", "VARCHAR", "DATE", "DOUBLE"]
BLOCKED_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
    "getvariable", "current_setting", "duckdb_settings", "duckdb_secrets",
}

# A miniature mm23.csv: column 0 holds row labels, rows 1-7 are metadata, rows 8+ are
# periods (years, quarters, months in one list), one column per series.
MINI_CSV = (
    "Title,CPI INDEX 00: ALL ITEMS 2015=100,CPI ANNUAL RATE 00: ALL ITEMS 2015=100,CPI wts: Durables GOODS\n"
    "CDID,D7BT,D7G7,A9ES\n"
    "PreUnit,,,\n"
    'Unit,"Index, base year = 100",%,\n'
    "Release Date,16-12-2026,16-12-2026,16-12-2026\n"
    "Next release,20 January 2027,20 January 2027,20 January 2027\n"
    "Important Notes,,,\n"
    "1988,,,\n"
    "2025,138.4,3.4,\n"
    "2026,,,98\n"
    "2025 Q4,139.8,3.3,\n"
    "2025 DEC,140.1,3.4,\n"
    "2026 NOV,144.5,3.6,\n"
)


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _table() -> dict:
    (table,) = _source()["tables"]
    return table


def _discovery_row() -> tuple:
    discover_sql = _source()["discovery"]["discover_sql"]
    (row,) = duckdb.connect().execute(discover_sql.rstrip().rstrip(";")).fetchall()
    return row


def test_ons_mm23_is_an_ogl_httpfs_csv_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["authority"].startswith("Office for National Statistics (ONS), United Kingdom")
    assert source["license_url"] == "https://www.nationalarchives.gov.uk/doc/open-government-licence/version/3/"
    assert "Open Government Licence v3.0" in source["attribution"]
    assert "unpivots" in source["attribution"]
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["discovery"]["namespace"] == NAMESPACE
    assert source["release"]["latest"]["method"] == "static-monthly-regenerated-csv"
    assert _table()["id"] == TABLE_ID


def test_ons_mm23_discovery_is_safe_source_controlled_sql() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]

    assert not set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower())) & BLOCKED_TOKENS
    assert discover_sql.count(";") == 1

    name, reader, path = _discovery_row()
    assert name == TABLE_ID
    assert reader == "sql"
    assert ";" not in path
    assert not set(re.findall(r"[A-Za-z0-9_]+", path.lower())) & BLOCKED_TOKENS
    assert READER_CALL in path
    assert "UNPIVOT" in path
    assert len(duckdb.extract_statements(path)) == 1


def test_ons_mm23_reader_unpivots_and_parses_periods(tmp_path: Path) -> None:
    csv = tmp_path / "mm23.csv"
    csv.write_text(MINI_CSV)
    path = _discovery_row()[2]
    # Read a local copy through the same reader; httpfs is not needed offline.
    sql = path.replace(URL, str(csv))
    con = duckdb.connect()

    described = con.execute(f"DESCRIBE {sql}").fetchall()
    assert [(d[0], d[1]) for d in described] == list(zip(COLUMNS, TYPES))

    release = datetime.date(2026, 12, 16)
    rows = con.execute(f"SELECT * FROM ({sql}) ORDER BY cdid, period_type, period_start").fetchall()
    assert rows == [
        ("A9ES", "CPI wts: Durables GOODS", None, release, "2026", "year", datetime.date(2026, 1, 1), 98.0),
        ("D7BT", "CPI INDEX 00: ALL ITEMS 2015=100", "Index, base year = 100", release, "2025 DEC", "month", datetime.date(2025, 12, 1), 140.1),
        ("D7BT", "CPI INDEX 00: ALL ITEMS 2015=100", "Index, base year = 100", release, "2026 NOV", "month", datetime.date(2026, 11, 1), 144.5),
        ("D7BT", "CPI INDEX 00: ALL ITEMS 2015=100", "Index, base year = 100", release, "2025 Q4", "quarter", datetime.date(2025, 10, 1), 139.8),
        ("D7BT", "CPI INDEX 00: ALL ITEMS 2015=100", "Index, base year = 100", release, "2025", "year", datetime.date(2025, 1, 1), 138.4),
        ("D7G7", "CPI ANNUAL RATE 00: ALL ITEMS 2015=100", "%", release, "2025 DEC", "month", datetime.date(2025, 12, 1), 3.4),
        ("D7G7", "CPI ANNUAL RATE 00: ALL ITEMS 2015=100", "%", release, "2026 NOV", "month", datetime.date(2026, 11, 1), 3.6),
        ("D7G7", "CPI ANNUAL RATE 00: ALL ITEMS 2015=100", "%", release, "2025 Q4", "quarter", datetime.date(2025, 10, 1), 3.3),
        ("D7G7", "CPI ANNUAL RATE 00: ALL ITEMS 2015=100", "%", release, "2025", "year", datetime.date(2025, 1, 1), 3.4),
    ]
    # Metadata rows never leak into observations and empty cells are dropped, not NULL.
    assert con.execute(f"SELECT count(*) FROM ({sql}) WHERE period_start IS NULL OR value IS NULL").fetchone() == (0,)


def test_ons_mm23_table_has_matching_validation_pair() -> None:
    table = _table()

    assert table["ref"] == REF
    assert list(table["columns_hint"]) == COLUMNS
    assert table["rows_basis"] == "full"
    assert table["rows_estimate"] > 1_000_000

    (validation,) = table["validations"]
    assert validation["id"] == REF
    assert validation["release"] == "latest"
    assert validation["source_release_floats"] is True
    assert validation["compare"] == "exact"
    assert validation["order_by"] == ["cdid", "period"]
    assert validation["limit"] == 10
    assert f"FROM {REF}\n" in validation["odd_sql"]
    assert URL in validation["direct_sql"]
    assert "UNPIVOT" in validation["direct_sql"]
    for cdid in ("D7BT", "D7G7", "L55O", "CZBH"):
        assert cdid in validation["direct_sql"]
        assert cdid in validation["odd_sql"]


def test_ons_mm23_warnings_cover_scan_cost_and_mixed_frequencies() -> None:
    table = _table()
    warnings = "\n".join(table["warnings"])

    assert "downloads the whole" in warnings
    assert "period_type" in warnings
    assert "parts per 1000" in warnings
    assert "2015=100" in warnings and "Jan 1987=100" in warnings
    assert "in place" in warnings
    assert "cpih01" in warnings
    assert any("frequency" in item for item in table["ask_for"])
