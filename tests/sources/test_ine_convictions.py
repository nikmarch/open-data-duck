from __future__ import annotations

import re
from pathlib import Path

import duckdb

from odd.registry import load_registry

ROW_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "ine.convictions"
NAMESPACE = "odd.ine.latest"
CSV_BASE = "https://www.ine.es/jaxiT3/files/t/en/csv_bdsc/"
INE_TABLES = {
    "offences_by_region": "26017",
    "convicted_by_province": "25707",
    "sentences_by_province": "25720",
}
COLUMNS = {
    "offences_by_region": ["region", "crime_group", "crime_chapter", "crime_subchapter", "year", "offences"],
    "convicted_by_province": ["province", "sex", "age_group", "year", "convicted_persons"],
    "sentences_by_province": ["province", "penalty_type", "year", "penalties"],
}
COUNT_COLUMN = {
    "offences_by_region": "offences",
    "convicted_by_province": "convicted_persons",
    "sentences_by_province": "penalties",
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


def test_ine_convictions_is_a_keyless_free_reuse_csv_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["authority"].startswith("Instituto Nacional de Estadística (INE), Spain")
    assert "Registro Central de Penados" in source["authority"]
    # INE's own legal notice (free re-use with source + last-update date), not a CC licence.
    assert source["license_url"].startswith("https://www.ine.es/ss/Satellite?")
    assert "cid=1254735849170" in source["license_url"]
    assert source["attribution"].startswith("Source: INE website: www.ine.es")
    assert "2026-07-14" in source["attribution"]
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["release"]["latest"]["url"] == f"{CSV_BASE}26017.csv"
    assert source["discovery"]["namespace"] == NAMESPACE
    assert list(_tables()) == list(INE_TABLES)
    for legacy_field in ("duckdb", "description", "homepage", "ai", "tags", "topics"):
        assert legacy_field not in source


def test_ine_discovery_is_safe_source_controlled_sql() -> None:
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
        count_column = COUNT_COLUMN[table_id]
        assert f"TRY_CAST(replace(Total, '.', '') AS BIGINT) AS {count_column}" in path
        assert "Periodo AS year" in path


def test_ine_facade_parses_dot_thousands_and_null_subtotals() -> None:
    path = _discovery_rows()["offences_by_region"][2]
    # Swap the remote read_csv (always the last clause) for raw INE-shaped rows:
    # dot thousands separator, NULL hierarchy cells, NULL suppressed count.
    sample = (
        "(VALUES "
        "('National Total', NULL, 'A Total Offenses', NULL, NULL, NULL, '2025', '461.224'), "
        "('National Total', '09 Cataluña', 'A Total Offenses', '1 Homicide and its forms', NULL, NULL, '2025', '219'), "
        "('National Total', '01 Andalucía', 'A Total Offenses', '1 Homicide and its forms', '1.4 Inducement to suicide', NULL, '2022', NULL)"
        ') AS t("National Total", "Autonomous Communities and Cities", "Type of crime: Nivel 1", '
        '"Type of crime: Nivel 2", "Type of crime: Nivel 3", "Type of crime: Nivel 4", Periodo, Total)'
    )
    local_sql = path[: path.index("FROM read_csv(")] + "FROM " + sample
    result = duckdb.connect().execute(local_sql)

    assert [d[0] for d in result.description] == COLUMNS["offences_by_region"]
    assert result.fetchall() == [
        (None, None, None, None, "2025", 461224),
        ("09 Cataluña", "1 Homicide and its forms", None, None, "2025", 219),
        ("01 Andalucía", "1 Homicide and its forms", "1.4 Inducement to suicide", None, "2022", None),
    ]


def test_ine_province_facades_rename_and_cast(tmp_path: Path) -> None:
    # INE jaxiT3 CSV: UTF-8 BOM, semicolon delimiter, dot thousands separator, CRLF.
    csv_path = tmp_path / "25707.csv"
    csv_path.write_bytes(
        b"\xef\xbb\xbf"
        + "Place of sentencing;Sex;Age;Periodo;Total\r\n"
        "National Total;Total;Total;2025;306.237\r\n"
        "28 Madrid;Males;Total;2025;28.890\r\n"
        "28 Madrid;Total;71 or more years;2025;588\r\n".encode()
    )
    path = _discovery_rows()["convicted_by_province"][2]
    local_sql = path.replace(f"{CSV_BASE}25707.csv", str(csv_path)).replace("delim = chr(59)", "delim = ';'")
    result = duckdb.connect().execute(local_sql)

    assert [d[0] for d in result.description] == COLUMNS["convicted_by_province"]
    assert result.fetchall() == [
        ("National Total", "Total", "Total", "2025", 306237),
        ("28 Madrid", "Males", "Total", "2025", 28890),
        ("28 Madrid", "Total", "71 or more years", "2025", 588),
    ]


def test_ine_tables_have_matching_validation_pairs() -> None:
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
        # INE republishes the same table id in place each July, so latest floats.
        assert validation["source_release_floats"] is True
        assert validation["compare"] == "exact"
        assert validation["limit"] in (4, 6)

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


def test_ine_warnings_cover_conviction_pitfalls() -> None:
    tables = _tables()
    for table in tables.values():
        warnings = "\n".join(table["warnings"])
        assert "2016" in warnings and "faltas" in warnings
        assert "2026-07-14" in warnings
        assert "sentencing court" in warnings
    offences = "\n".join(tables["offences_by_region"]["warnings"])
    assert "double counts" in offences
    assert "crime_chapter IS NULL" in offences
    assert "region IS NULL" in offences
    assert "eurostat.crime" in offences and "dst.statbank.crime" in offences
    assert "80 rows have NULL" in offences
    convicted = "\n".join(tables["convicted_by_province"]["warnings"])
    assert "sex <> 'Total' AND age_group <> 'Total'" in convicted
    sentences = "\n".join(tables["sentences_by_province"]["warnings"])
    assert "'A Penalties'" in sentences
    assert "exceed offences" in sentences
