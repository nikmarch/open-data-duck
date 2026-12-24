from __future__ import annotations

import re
from pathlib import Path

import duckdb

from odd.registry import load_registry

ROW_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "ine.ipc"
NAMESPACE = "odd.ine.latest"
CSV_BASE = "https://www.ine.es/jaxiT3/files/t/en/csv_bdsc/"
INE_TABLES = {
    "cpi_national_by_group_monthly": "76125",
    "cpi_region_by_group_monthly": "76136",
}
COLUMNS = {
    "cpi_national_by_group_monthly": ["ecoicop_group", "measure", "period", "year", "month", "value"],
    "cpi_region_by_group_monthly": [
        "region", "region_code", "ecoicop_group", "measure", "period", "year", "month", "value",
    ],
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


def _local_path(table_id: str, csv_path: Path) -> str:
    path = _discovery_rows()[table_id][2]
    return path.replace(f"{CSV_BASE}{INE_TABLES[table_id]}.csv", str(csv_path)).replace(
        "delim = chr(59)", "delim = ';'"
    )


def test_ine_ipc_is_a_keyless_free_reuse_csv_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["authority"].startswith("Instituto Nacional de Estadística (INE), Spain")
    assert "Índice de Precios de Consumo" in source["authority"]
    # INE's own legal notice (free re-use with source + last-update date), not a CC licence.
    assert source["license_url"].startswith("https://www.ine.es/ss/Satellite?")
    assert "cid=1254735849170" in source["license_url"]
    assert source["attribution"].startswith("Source: INE website: www.ine.es")
    assert "tables 76125 and 76136, last updated 2026-12-18" in source["attribution"]
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["release"]["latest"]["url"] == f"{CSV_BASE}76125.csv"
    assert source["discovery"]["namespace"] == NAMESPACE
    assert list(_tables()) == list(INE_TABLES)
    for legacy_field in ("duckdb", "description", "homepage", "ai", "tags", "topics"):
        assert legacy_field not in source


def test_ine_ipc_does_not_collide_with_other_ine_tables() -> None:
    registry = load_registry(REGISTRY_PATH)
    ine_sources = [source for source in registry["sources"] if source.get("discovery", {}).get("namespace") == NAMESPACE]
    assert {source["id"] for source in ine_sources} >= {"ine.convictions", "ine.housing", SOURCE_ID}
    refs = [table["ref"] for source in ine_sources for table in source["tables"]]
    assert len(refs) == len(set(refs))


def test_ine_ipc_discovery_is_safe_source_controlled_sql() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]

    assert not set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower())) & BLOCKED_TOKENS
    # Native validation rejects any semicolon, so the CSV delimiter is chr(59).
    assert discover_sql.count(";") == 1
    assert "chr(59)" in discover_sql

    rows = _discovery_rows()
    assert list(rows) == list(INE_TABLES)
    for table_id, (name, reader, path) in rows.items():
        assert reader == "sql"
        assert ";" not in path
        assert not set(re.findall(r"[A-Za-z0-9_]+", path.lower())) & BLOCKED_TOKENS
        assert (
            f"read_csv('{CSV_BASE}{INE_TABLES[table_id]}.csv', delim = chr(59), header = true, all_varchar = true)"
            in path
        )
        # IPC uses a decimal comma; never strip dots.
        assert "TRY_CAST(replace(Total, ',', '.') AS DOUBLE) AS value" in path
        assert "replace(Total, '.', '')" not in path
        assert "Periodo AS period" in path
        assert "TRY_CAST(left(Periodo, 4) AS INTEGER) AS year" in path
        assert "TRY_CAST(substr(Periodo, 6) AS INTEGER) AS month" in path


def test_ine_ipc_national_facade_parses_decimal_comma(tmp_path: Path) -> None:
    # INE jaxiT3 CSV: UTF-8 BOM, semicolon delimiter, decimal comma, CRLF, Spanish 'Periodo' header.
    csv_path = tmp_path / "76125.csv"
    csv_path.write_bytes(
        b"\xef\xbb\xbf"
        + "ECOICOP ver.2 Groups;Type of data;Periodo;Total\r\n"
        "Overall index;Index;2026M11;105,023\r\n"
        "Overall index;Annual change;2026M11;4\r\n"
        "Overall index;Monthly change;2026M11;-0,6\r\n"
        "01 Food and non-alcoholic beverages;Index;2002M01;58,717\r\n".encode()
    )
    result = duckdb.connect().execute(_local_path("cpi_national_by_group_monthly", csv_path))

    assert [d[0] for d in result.description] == COLUMNS["cpi_national_by_group_monthly"]
    assert [str(d[1]) for d in result.description][3:] == ["INTEGER", "INTEGER", "DOUBLE"]
    assert result.fetchall() == [
        ("Overall index", "Index", "2026M11", 2026, 11, 105.023),
        ("Overall index", "Annual change", "2026M11", 2026, 11, 4.0),
        ("Overall index", "Monthly change", "2026M11", 2026, 11, -0.6),
        ("01 Food and non-alcoholic beverages", "Index", "2002M01", 2002, 1, 58.717),
    ]


def test_ine_ipc_region_facade_nulls_national_and_splits_code(tmp_path: Path) -> None:
    csv_path = tmp_path / "76136.csv"
    csv_path.write_bytes(
        b"\xef\xbb\xbf"
        + "Autonomous Communities and Cities;ECOICOP ver.2 Groups;Type of data;Periodo;Total\r\n"
        "National;Overall index;Annual change;2026M11;4\r\n"
        "01 Andalucía;Overall index;Annual change;2026M11;3,8\r\n"
        "13 Madrid, Comunidad de;Overall index;Index;2026M11;105,63\r\n"
        "19 Melilla;07 Transport;Year-to-date change;2026M02;-1,2\r\n".encode()
    )
    result = duckdb.connect().execute(_local_path("cpi_region_by_group_monthly", csv_path))

    assert [d[0] for d in result.description] == COLUMNS["cpi_region_by_group_monthly"]
    assert result.fetchall() == [
        (None, None, "Overall index", "Annual change", "2026M11", 2026, 11, 4.0),
        ("01 Andalucía", "01", "Overall index", "Annual change", "2026M11", 2026, 11, 3.8),
        ("13 Madrid, Comunidad de", "13", "Overall index", "Index", "2026M11", 2026, 11, 105.63),
        ("19 Melilla", "19", "07 Transport", "Year-to-date change", "2026M02", 2026, 2, -1.2),
    ]


def test_ine_ipc_tables_have_matching_validation_pairs() -> None:
    rows = _discovery_rows()
    for table_id, table in _tables().items():
        ref = f"{NAMESPACE}.{table_id}"
        assert table["ref"] == ref
        assert list(table["columns_hint"]) == COLUMNS[table_id]
        assert table["rows_basis"] == "full"
        assert ROW_DATE.fullmatch(table["rows_as_of"])

        (validation,) = table["validations"]
        assert validation["id"] == ref
        assert validation["release"] == "latest"
        # INE republishes the same table id in place every month, so latest floats.
        assert validation["source_release_floats"] is True
        assert validation["compare"] == "exact"
        assert validation["limit"] == 10

        direct_sql = validation["direct_sql"]
        odd_sql = validation["odd_sql"]
        assert "read_csv" not in odd_sql
        assert f"FROM {ref}\n" in odd_sql
        # The control query wraps the same facade SELECT with a literal ';' delimiter.
        facade = rows[table_id][2].replace("delim = chr(59)", "delim = ';'")
        assert f"FROM ({facade})\n" in direct_sql

        def select_and_tail(sql: str) -> str:
            start = sql.index("\nSELECT ")
            select = sql[start : sql.index("\n", start + 1)]
            return select + sql[sql.index("\nWHERE ") :]

        assert select_and_tail(direct_sql) == select_and_tail(odd_sql)


def test_ine_ipc_warnings_cover_cpi_pitfalls() -> None:
    tables = _tables()
    for table in tables.values():
        warnings = "\n".join(table["warnings"])
        assert "Cite the last-update date" in warnings
        assert "Smoke sample on 2026-12-22" in warnings
        assert "filter measure" in warnings
    national = "\n".join(tables["cpi_national_by_group_monthly"]["warnings"])
    assert "Base 2025 = 100" in national and "50902" in national
    assert "ECOICOP ver.2 has 13 divisions" in national
    assert "HICP" in national
    regional = "\n".join(tables["cpi_region_by_group_monthly"]["warnings"])
    assert "27 MB" in regional and "materialize" in regional
    assert "region IS NULL rows are the Spain national total" in regional
    assert "not price levels" in regional
