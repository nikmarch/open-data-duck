from __future__ import annotations

import re
from pathlib import Path

import duckdb

from odd.registry import load_registry

ROW_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "ine.epa"
NAMESPACE = "odd.ine.latest"
CSV_BASE = "https://www.ine.es/jaxiT3/files/t/en/csv_bdsc/"
INE_TABLES = {
    "unemployment_rate_region_age": "65334",
    "labour_rates_province": "65349",
}
COLUMNS = {
    "unemployment_rate_region_age": [
        "sex", "region", "region_code", "age_group", "period", "year", "quarter", "unemployment_rate_pct",
    ],
    "labour_rates_province": [
        "sex", "province", "province_code", "rate", "period", "year", "quarter", "value_pct",
    ],
}
VALUE_COLUMN = {
    "unemployment_rate_region_age": "unemployment_rate_pct",
    "labour_rates_province": "value_pct",
}
QUARTER_SQL = "CASE substr(Periodo, 6) WHEN 'I' THEN 1 WHEN 'II' THEN 2 WHEN 'III' THEN 3 WHEN 'IV' THEN 4 END AS quarter"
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


def test_ine_epa_is_a_keyless_free_reuse_csv_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["authority"].startswith("Instituto Nacional de Estadística (INE), Spain")
    assert "Encuesta de Población Activa" in source["authority"]
    # INE's own legal notice (free re-use with source + last-update date), not a CC licence.
    assert source["license_url"].startswith("https://www.ine.es/ss/Satellite?")
    assert "cid=1254735849170" in source["license_url"]
    assert source["attribution"].startswith("Source: INE website: www.ine.es")
    assert "tables 65334 and 65349, last updated 2026-10-27" in source["attribution"]
    assert "'..' suppressed cells become NULL" in source["attribution"]
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["release"]["latest"]["url"] == f"{CSV_BASE}65334.csv"
    assert source["discovery"]["namespace"] == NAMESPACE
    assert list(_tables()) == list(INE_TABLES)
    for legacy_field in ("duckdb", "description", "homepage", "ai", "tags", "topics"):
        assert legacy_field not in source


def test_ine_epa_does_not_collide_with_other_ine_tables() -> None:
    registry = load_registry(REGISTRY_PATH)
    ine_sources = [source for source in registry["sources"] if source.get("discovery", {}).get("namespace") == NAMESPACE]
    assert {source["id"] for source in ine_sources} >= {"ine.convictions", "ine.housing", "ine.ipc", SOURCE_ID}
    refs = [table["ref"] for source in ine_sources for table in source["tables"]]
    assert len(refs) == len(set(refs))


def test_ine_epa_discovery_is_safe_source_controlled_sql() -> None:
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
        # EPA rates use a decimal comma and '..' for suppressed cells; TRY_CAST turns '..' into NULL.
        assert f"TRY_CAST(replace(Total, ',', '.') AS DOUBLE) AS {VALUE_COLUMN[table_id]}" in path
        assert "replace(Total, '.', '')" not in path
        assert "Periodo AS period" in path
        assert "TRY_CAST(left(Periodo, 4) AS INTEGER) AS year" in path
        assert QUARTER_SQL in path
    # INE's English age label 'Under 25 years of age ' carries a trailing space.
    assert "trim(Age) AS age_group" in rows["unemployment_rate_region_age"][2]


def test_ine_epa_region_facade_decodes_roman_quarters_and_suppressed_cells(tmp_path: Path) -> None:
    # INE jaxiT3 CSV: UTF-8 BOM, semicolon delimiter, decimal comma, CRLF, Spanish 'Periodo' header,
    # Roman-numeral quarters, '..' for suppressed cells and a trailing space in one age label.
    csv_path = tmp_path / "65334.csv"
    csv_path.write_bytes(
        b"\xef\xbb\xbf"
        + "Sex;Autonomous Communities and Cities;Age;Periodo;Total\r\n"
        "Both genders;National Total;Total;2026QIII;10,18\r\n"
        "Both genders;01 Andalucía;Total;2026QII;14,56\r\n"
        "Males;01 Andalucía;Total;2026QII;13\r\n"
        "Females;13 Madrid, Comunidad de;Under 25 years of age ;2026QI;20,5\r\n"
        "Both genders;19 Melilla;From 16 to 19 years;2002QIV;..\r\n".encode()
    )
    result = duckdb.connect().execute(_local_path("unemployment_rate_region_age", csv_path))

    assert [d[0] for d in result.description] == COLUMNS["unemployment_rate_region_age"]
    assert [str(d[1]) for d in result.description][5:] == ["INTEGER", "INTEGER", "DOUBLE"]
    assert result.fetchall() == [
        ("Both genders", "National Total", None, "Total", "2026QIII", 2026, 3, 10.18),
        ("Both genders", "01 Andalucía", "01", "Total", "2026QII", 2026, 2, 14.56),
        ("Males", "01 Andalucía", "01", "Total", "2026QII", 2026, 2, 13.0),
        ("Females", "13 Madrid, Comunidad de", "13", "Under 25 years of age", "2026QI", 2026, 1, 20.5),
        ("Both genders", "19 Melilla", "19", "From 16 to 19 years", "2002QIV", 2002, 4, None),
    ]


def test_ine_epa_province_facade_splits_code_and_keeps_rate_label(tmp_path: Path) -> None:
    csv_path = tmp_path / "65349.csv"
    csv_path.write_bytes(
        b"\xef\xbb\xbf"
        + "Sex;Provinces;Rates;Periodo;Total\r\n"
        "Both genders;National Total;Activity rate;2026QIII;59,52\r\n"
        "Both genders;National Total;Unemployment rate;2026QIII;10,18\r\n"
        "Both genders;28 Madrid;Employment rate;2026QIII;58,11\r\n"
        "Females;01 Araba/Álava;Activity rate;2013QI;55,3\r\n"
        "Males;52 Melilla;Unemployment rate;2002QII;..\r\n".encode()
    )
    result = duckdb.connect().execute(_local_path("labour_rates_province", csv_path))

    assert [d[0] for d in result.description] == COLUMNS["labour_rates_province"]
    assert [str(d[1]) for d in result.description][5:] == ["INTEGER", "INTEGER", "DOUBLE"]
    assert result.fetchall() == [
        ("Both genders", "National Total", None, "Activity rate", "2026QIII", 2026, 3, 59.52),
        ("Both genders", "National Total", None, "Unemployment rate", "2026QIII", 2026, 3, 10.18),
        ("Both genders", "28 Madrid", "28", "Employment rate", "2026QIII", 2026, 3, 58.11),
        ("Females", "01 Araba/Álava", "01", "Activity rate", "2013QI", 2013, 1, 55.3),
        ("Males", "52 Melilla", "52", "Unemployment rate", "2002QII", 2002, 2, None),
    ]


def test_ine_epa_tables_have_matching_validation_pairs() -> None:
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
        # INE republishes the same table id in place every quarter, so latest floats.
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


def test_ine_epa_warnings_cover_labour_force_pitfalls() -> None:
    tables = _tables()
    for table in tables.values():
        warnings = "\n".join(table["warnings"])
        assert "Cite the last-update date" in warnings
        assert "Smoke sample on 2026-12-22" in warnings
        assert "break at 2021QI" in warnings
        assert "not seasonally adjusted" in warnings
        assert "never sum or average" in warnings
    region = "\n".join(tables["unemployment_rate_region_age"]["warnings"])
    assert "Filter age_group and sex" in region
    assert "it is not zero" in region and "171 cells" in region
    assert "ilo.*" in region
    province = "\n".join(tables["labour_rates_province"]["warnings"])
    assert "always filter rate" in province
    assert "aged 16 and over" in province and "Eurostat" in province
    assert "Soria, Teruel" in province
