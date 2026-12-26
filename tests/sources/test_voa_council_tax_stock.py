from __future__ import annotations

import json
import re
from pathlib import Path

import duckdb

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "voa.council-tax-stock"
NAMESPACE = "odd.voa.x2026"
KEYS = {"geography", "ba_code", "ecode", "area_name", "band"}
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


def _discovered() -> dict[str, tuple[str, dict]]:
    rows = duckdb.connect().execute(_source()["discovery"]["discover_sql"]).fetchall()
    assert {row[1] for row in rows} == {"read_csv"}
    return {row[0]: (row[2], json.loads(row[4])) for row in rows}


def test_voa_is_a_keyless_ogl_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["license_url"] == "https://www.nationalarchives.gov.uk/doc/open-government-licence/version/3/"
    assert "Open Government Licence v3.0" in source["attribution"]
    assert "auth" not in source
    assert source["discovery"]["namespace"] == NAMESPACE


def test_voa_discovery_is_safe_and_types_every_documented_column() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]
    assert not set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower())) & BLOCKED_TOKENS
    assert discover_sql.count(";") == 1

    discovered = _discovered()
    tables = _tables()
    assert list(discovered) == list(tables)
    for table_id, (path, options) in discovered.items():
        assert path.startswith("zip://https://assets.publishing.service.gov.uk/media/")
        assert path.endswith("_2026_03_31.csv")
        assert list(options["columns"]) == list(tables[table_id]["columns_hint"])
        for column, column_type in options["columns"].items():
            assert column_type == ("VARCHAR" if column in KEYS else "BIGINT"), column


def test_voa_reader_options_keep_zero_apart_from_suppressed_counts(tmp_path: Path) -> None:
    _, options = _discovered()["band_by_area"]
    rows = [
        list(options["columns"]),
        ["LAUA", "0114", "E06000047", "County Durham UA", "10", "[c]", "0", "0", "0", "0", "0", "0", "[z]", "20"],
        ["REGL", "N/A", "E12000001", "North East", "10", "0", "0", "0", "0", "0", "0", "0", "[z]", "10"],
    ]
    # Upstream starts with a UTF-8 byte order mark and quotes every value.
    csv_path = tmp_path / "ctsop.csv"
    csv_path.write_text("\n".join(",".join(f'"{value}"' for value in row) for row in rows) + "\n", encoding="utf-8-sig")

    result = duckdb.connect().execute(
        f"SELECT ba_code, band_a, band_b, band_c, band_i FROM read_csv('{csv_path.as_posix()}', "
        f"header = {options['header']}, nullstr = {options['nullstr']}, columns = {options['columns']}) ORDER BY ecode"
    ).fetchall()

    assert result == [("0114", 10, None, 0, None), (None, 10, 0, 0, None)]


def test_voa_validation_pairs_read_the_discovered_files() -> None:
    discovered = _discovered()
    for table_id, table in _tables().items():
        (validation,) = table["validations"]
        assert table["ref"] == validation["id"] == f"{NAMESPACE}.{table_id}"
        assert validation["release"] == "x2026"
        assert validation["compare"] == "exact"
        assert f"read_csv('{discovered[table_id][0]}'" in validation["direct_sql"]
        assert f"FROM {table['ref']}\n" in validation["odd_sql"]
