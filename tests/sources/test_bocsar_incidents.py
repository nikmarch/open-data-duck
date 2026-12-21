from __future__ import annotations

import datetime
import re
from pathlib import Path

import duckdb

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "bocsar.incidents"
NAMESPACE = "odd.bocsar.latest"
BLOB = "https://bocsarblob.blob.core.windows.net/bocsar-open-data/"
ARCHIVES = {
    "incidents_by_postcode_monthly": ("PostcodeData", "Postcode", "postcode"),
    "incidents_by_suburb_monthly": ("SuburbData", "Suburb", "suburb"),
}
BLOCKED_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
    "getvariable", "current_setting", "duckdb_settings", "duckdb_secrets",
}


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _tables() -> dict[str, dict]:
    return {table["id"]: table for table in _source()["tables"]}


def _discovery_rows() -> dict[str, tuple]:
    discover_sql = _source()["discovery"]["discover_sql"]
    rows = duckdb.connect().execute(discover_sql.rstrip().rstrip(";")).fetchall()
    return {row[0]: row for row in rows}


def _columns(key_column: str) -> list[str]:
    return [key_column, "offence_category", "subcategory", "month", "incidents"]


def test_bocsar_is_a_cc_by_zipfs_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["authority"].startswith("NSW Bureau of Crime Statistics and Research (BOCSAR)")
    assert source["license_url"] == "https://dcj.nsw.gov.au/statements/copyright-and-disclaimer.html"
    assert "CC BY 4.0" in source["attribution"]
    assert "unpivots" in source["attribution"]
    assert source["requirements"] == {
        "duckdb_extensions": ["httpfs", {"name": "zipfs", "repository": "community"}]
    }
    assert source["discovery"]["namespace"] == NAMESPACE
    assert sorted(_tables()) == sorted(ARCHIVES)


def test_bocsar_discovery_is_safe_source_controlled_sql() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]

    assert not set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower())) & BLOCKED_TOKENS
    assert discover_sql.count(";") == 1

    rows = _discovery_rows()
    assert list(rows) == list(ARCHIVES)
    for name, (_, reader, path) in rows.items():
        archive, _, _ = ARCHIVES[name]
        assert reader == "sql"
        assert ";" not in path
        assert not set(re.findall(r"[A-Za-z0-9_]+", path.lower())) & BLOCKED_TOKENS
        # The member name carries the quarter (SuburbData26Q3.csv), so it is globbed.
        assert f"read_csv('zip://{BLOB}{archive}.zip/*.csv', header = true, all_varchar = true)" in path
        assert len(duckdb.extract_statements(path)) == 1


def test_bocsar_reader_unpivots_every_month_column(tmp_path: Path) -> None:
    rows = _discovery_rows()
    con = duckdb.connect()

    for name, (archive, key_header, key_column) in ARCHIVES.items():
        csv = tmp_path / f"{archive}.csv"
        key = "Bondi" if key_column == "suburb" else "2026"
        csv.write_text(
            f'{key_header},Offence category,Subcategory,Jan 1995,Feb 1995,Dec 2025\n'
            f'{key},Theft,Break and enter dwelling,7,0,1\n'
            f'{key},Homicide,Murder *,0,1,0\n'
        )
        url = f"zip://{BLOB}{archive}.zip/*.csv"
        path = rows[name][2]
        assert url in path
        # Read a local plain CSV through the same reader; zipfs is not needed offline.
        sql = path.replace(url, str(csv))

        described = con.execute(f"DESCRIBE {sql}").fetchall()
        assert [(d[0], d[1]) for d in described] == list(
            zip(_columns(key_column), ["VARCHAR", "VARCHAR", "VARCHAR", "DATE", "BIGINT"])
        )
        assert con.execute(f"SELECT * FROM ({sql}) ORDER BY ALL").fetchall() == [
            (key, "Homicide", "Murder *", datetime.date(1995, 1, 1), 0),
            (key, "Homicide", "Murder *", datetime.date(1995, 2, 1), 1),
            (key, "Homicide", "Murder *", datetime.date(2025, 12, 1), 0),
            (key, "Theft", "Break and enter dwelling", datetime.date(1995, 1, 1), 7),
            (key, "Theft", "Break and enter dwelling", datetime.date(1995, 2, 1), 0),
            (key, "Theft", "Break and enter dwelling", datetime.date(2025, 12, 1), 1),
        ]


def test_bocsar_tables_have_matching_validation_pairs() -> None:
    for table_id, table in _tables().items():
        archive, _, key_column = ARCHIVES[table_id]
        ref = f"{NAMESPACE}.{table_id}"
        assert table["ref"] == ref
        assert list(table["columns_hint"]) == _columns(key_column)
        assert table["rows_basis"] == "full"

        (validation,) = table["validations"]
        assert validation["id"] == ref
        assert validation["release"] == "latest"
        assert validation["source_release_floats"] is True
        assert validation["compare"] == "exact"
        assert validation["order_by"] == [key_column, "month"]
        assert f"FROM {ref}\n" in validation["odd_sql"]
        assert f"zip://{BLOB}{archive}.zip/*.csv" in validation["direct_sql"]
        assert "UNPIVOT" in validation["direct_sql"]


def test_bocsar_warnings_cover_scan_cost_and_semantics() -> None:
    for table in _tables().values():
        warnings = "\n".join(table["warnings"])
        assert "downloads the whole" in warnings
        assert "not offenders" in warnings
        assert "zipfs" in warnings
    suburb = "\n".join(_tables()["incidents_by_suburb_monthly"]["warnings"])
    assert "Murder *" in suburb
    assert "globs the member name" in suburb
    postcode = "\n".join(_tables()["incidents_by_postcode_monthly"]["warnings"])
    assert "annually" in postcode
