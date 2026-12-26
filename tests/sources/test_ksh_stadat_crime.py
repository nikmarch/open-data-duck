from __future__ import annotations

import re
from pathlib import Path

import duckdb

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "ksh.stadat.crime"
NAMESPACE = "odd.ksh_stadat_crime.latest"
BASE = "https://www.ksh.hu/stadat_files/iga/en"
FILES = {
    "judicial_summary": "iga0001",
    "judicial_long_series": "iga0002",
    "registered_crimes_by_type": "iga0003",
    "convicted_persons": "iga0006",
    "prison_inmates": "iga0007",
    "registered_crimes_by_region": "iga0008",
    "perpetrators_by_region": "iga0009",
    "victims_by_region": "iga0010",
}
COLUMNS = {
    "judicial_summary": [
        "year", "registered_crimes", "registered_crimes_per_100k", "registered_offenders",
        "registered_offenders_per_100k", "perpetration_incidents", "perpetration_incidents_per_100k",
        "victims", "victims_per_100k", "victimisation_incidents", "victimisation_incidents_per_100k",
        "persons_sentenced", "persons_sentenced_per_100k",
    ],
    "judicial_long_series": [
        "year", "crimes", "offenders_juveniles", "offenders_adults", "offenders_total",
        "sentenced_juveniles", "sentenced_adults", "sentenced_total",
    ],
    "registered_crimes_by_type": ["year", "crime_type", "value"],
    "convicted_persons": ["year", "juveniles", "adults", "total", "females", "convicts_per_100k"],
    "prison_inmates": ["year", "arrested", "convicted", "forced_therapy", "imprisoned", "detainees", "total", "male", "female"],
    "registered_crimes_by_region": ["territorial_unit", "level", "crime_group", "year", "crimes"],
    "perpetrators_by_region": ["territorial_unit", "level", "age_group", "measure", "period", "year", "value"],
    "victims_by_region": ["territorial_unit", "level", "age_group", "measure", "period", "year", "value"],
}
YEAR_PER_ROW = ("judicial_summary", "judicial_long_series", "convicted_persons", "prison_inmates")
BY_REGION = ("registered_crimes_by_region", "perpetrators_by_region", "victims_by_region")
BLOCKED_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
    "getvariable", "current_setting", "duckdb_settings", "duckdb_secrets",
}

# Minimal Windows-1250 fixtures with the real STADAT layouts: a title row, the
# English header, then data rows with space thousands separators, '..' and the
# en dash (0x96 in Windows-1250, which is why latin-1 / iso-8859-2 fail upstream).
IGA0007 = (
    "11.1.1.7. Prison inmates by type of detention and sex [person];;;;;;;;\r\n"
    "Year;Type of detention: arrested persons;Type of detention: convicted persons;"
    "Type of detention: persons sentenced to forced therapy;Type of detention: imprisoned;"
    "Type of detention: detainees;Total;Of which: male;Of which: female\r\n"
    "1990;3 246;8 819;146;30;\u2013;12 241;..;..\r\n"
    "2025;4 858;13 986;207;773;\u2013;19 824;18 046;1 778\r\n"
)
IGA0003 = (
    "11.1.1.3. Registered crimes;;;;\r\n"
    "Year;Total;Of which: homicide;Of which: domestic violence;"
    "Crimes per one hundred thousand inhabitants aged 14 years and over\r\n"
    "2009;394 034;140;..;4 555\r\n"
    "2025;186 837;77;968;2 267\r\n"
)
IGA0008 = (
    "11.1.2.1. Registered crimes by county and region;;;;\r\n"
    "Name of the territorial unit;Level of the territorial unit;2009;2024;2025\r\n"
    "Total number of crimes;;;;\r\n"
    "Budapest;capital, region;104 253;54 949;43 910\r\n"
    "Gy\u0151r-Moson-Sopron;county;9 001;4 002;4 003\r\n"
    "Total;country;394 034;233 470;186 837\r\n"
    "Of which:;;;;\r\n"
    "larceny;;;;\r\n"
    "Budapest ;capital, region;50 000;11 000;10 000\r\n"
    "Total;country;162 945;58 419;50 063\r\n"
)
IGA0009 = (
    "11.1.2.2. Registered perpetrators, perpetration incidents by county and region;;;;;\r\n"
    "Name of the territorial unit;Level of the territorial unit;\"Perpetrators\n2017\";"
    "\"Perpetrators\n1st half 2018\";\"Perpetration incidents\n2nd half 2018\";\"Perpetration incidents\n2025\"\r\n"
    "Juveniles (aged 14\u201317 years);;;;;\r\n"
    "Budapest;capital, region;1 200;600;700;1 300\r\n"
    "Total;country;9 000;4 500;5 000;8 000\r\n"
    "Total;;;;;\r\n"
    "Budapest;capital, region;30 000;15 000;17 000;37 931\r\n"
    "Total;country;100 000;50 000;60 000;169 278\r\n"
)


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _tables() -> dict[str, dict]:
    return {table["id"]: table for table in _source()["tables"]}


def _discovery_rows() -> dict[str, tuple]:
    discover_sql = _source()["discovery"]["discover_sql"]
    rows = duckdb.connect().execute(discover_sql.rstrip().rstrip(";")).fetchall()
    return {row[0]: row for row in rows}


def _url(table_id: str) -> str:
    return f"{BASE}/{FILES[table_id]}.csv"


def _local_facade(table_id: str, tmp_path: Path, text: str) -> duckdb.DuckDBPyRelation:
    csv_path = tmp_path / f"{FILES[table_id]}.csv"
    csv_path.write_bytes(text.encode("windows-1250"))
    path = _discovery_rows()[table_id][2]
    assert f"read_csv('{_url(table_id)}', delim = chr(59), header = false, skip = " in path
    assert "encoding = 'windows-1250'" in path and "all_varchar = true" in path
    local_sql = path.replace(f"'{_url(table_id)}'", f"'{csv_path}'")
    connection = duckdb.connect()
    connection.execute("INSTALL encodings; LOAD encodings;")
    return connection.sql(local_sql)


def test_ksh_stadat_crime_is_a_cc_by_windows_1250_csv_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["categories"] == ["crime-justice"]
    assert source["geography"] == [{"level": "country", "code": "HU"}]
    assert source["authority"].startswith("Hungarian Central Statistical Office")
    assert "STADAT" in source["authority"]
    assert source["license_url"] == "https://www.ksh.hu/copyright_hungarian_central_statistical_office"
    assert source["attribution"].startswith("Source: HCSO / ksh.hu, STADAT tables 11.1.1.1")
    assert "Creative Commons Attribution 4.0" in source["attribution"]
    assert source["requirements"] == {"duckdb_extensions": ["httpfs", "encodings"]}
    assert source["release"]["latest"] == {"method": "static-url", "url": _url("judicial_summary")}
    assert source["discovery"]["namespace"] == NAMESPACE
    assert list(_tables()) == list(COLUMNS)


def test_ksh_stadat_crime_discovery_is_safe_source_controlled_sql() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]

    # Native ValidateSourceControlledSql splits on every non-alphanumeric char and
    # rejects any semicolon, so the delimiter must be chr(59) and no label may
    # collapse to a blocked word.
    assert not set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower())) & BLOCKED_TOKENS
    assert discover_sql.count(";") == 1

    rows = _discovery_rows()
    assert list(rows) == list(COLUMNS)
    for table_id, (name, reader, path) in rows.items():
        assert reader == "sql"
        assert ";" not in path
        assert not set(re.findall(r"[A-Za-z0-9_]+", path.lower())) & BLOCKED_TOKENS
        assert path.count("read_csv(") == 1
        assert f"read_csv('{_url(table_id)}'" in path
        assert "TRY_CAST(replace(" in path and "AS BIGINT)" in path
        if table_id in YEAR_PER_ROW:
            assert "skip = 2" in path
            assert f"names = [{', '.join(repr(c) for c in COLUMNS[table_id])}]" in path
            assert "WHERE TRY_CAST(year AS INTEGER) IS NOT NULL" in path
        else:
            assert "skip = 1" in path
            assert "UNPIVOT raw ON COLUMNS(* EXCLUDE (" in path
        if table_id in BY_REGION:
            assert "names = ['territorial_unit', 'level']" in path
            assert "last_value(CASE WHEN level IS NULL THEN territorial_unit END IGNORE NULLS)" in path
            assert "WHERE blk.level IS NOT NULL AND hdr.year IS NOT NULL" in path
    assert "regexp_replace(val, '^Of which: ', '')" in rows["registered_crimes_by_type"][2]
    for table_id in ("perpetrators_by_region", "victims_by_region"):
        assert "split_part(val, chr(10), 1)" in rows[table_id][2]  # two-line quoted header
        assert "regexp_extract(val, '(\\d{4})', 1)" in rows[table_id][2]


def test_ksh_stadat_crime_year_per_row_facade_casts_hungarian_integers(tmp_path: Path) -> None:
    rel = _local_facade("prison_inmates", tmp_path, IGA0007)

    assert rel.columns == COLUMNS["prison_inmates"]
    assert [str(t) for t in rel.types] == ["INTEGER"] + ["BIGINT"] * 8
    # Title and header rows dropped; '..' and the en dash arrive as NULL.
    assert rel.order("year").fetchall() == [
        (1990, 3246, 8819, 146, 30, None, 12241, None, None),
        (2025, 4858, 13986, 207, 773, None, 19824, 18046, 1778),
    ]


def test_ksh_stadat_crime_by_type_facade_unpivots_header_labels(tmp_path: Path) -> None:
    rel = _local_facade("registered_crimes_by_type", tmp_path, IGA0003)

    assert rel.columns == COLUMNS["registered_crimes_by_type"]
    assert [str(t) for t in rel.types] == ["INTEGER", "VARCHAR", "BIGINT"]
    assert rel.order("year, crime_type").fetchall() == [
        (2009, "crimes per one hundred thousand inhabitants aged 14 years and over", 4555),
        (2009, "domestic violence", None),
        (2009, "homicide", 140),
        (2009, "total", 394034),
        (2025, "crimes per one hundred thousand inhabitants aged 14 years and over", 2267),
        (2025, "domestic violence", 968),
        (2025, "homicide", 77),
        (2025, "total", 186837),
    ]


def test_ksh_stadat_crime_by_region_facade_carries_block_labels_down(tmp_path: Path) -> None:
    rel = _local_facade("registered_crimes_by_region", tmp_path, IGA0008)

    assert rel.columns == COLUMNS["registered_crimes_by_region"]
    assert [str(t) for t in rel.types] == ["VARCHAR", "VARCHAR", "VARCHAR", "INTEGER", "BIGINT"]
    rows = rel.order("crime_group, territorial_unit, year").fetchall()
    # Block header rows ('Total number of crimes', 'Of which:', 'larceny') are dropped
    # and their label travels down; 'Of which:' itself is replaced by the next label.
    assert {row[2] for row in rows} == {"total number of crimes", "larceny"}
    assert len(rows) == 5 * 3
    assert [row for row in rows if row[0] == "Budapest" and row[2] == "total number of crimes"] == [
        ("Budapest", "capital, region", "total number of crimes", 2009, 104253),
        ("Budapest", "capital, region", "total number of crimes", 2024, 54949),
        ("Budapest", "capital, region", "total number of crimes", 2025, 43910),
    ]
    # Windows-1250 diacritics decoded and the trailing space of 'Budapest ' trimmed.
    assert [row for row in rows if row[0].startswith("Gy")] == [
        ("Győr-Moson-Sopron", "county", "total number of crimes", 2009, 9001),
        ("Győr-Moson-Sopron", "county", "total number of crimes", 2024, 4002),
        ("Győr-Moson-Sopron", "county", "total number of crimes", 2025, 4003),
    ]
    assert [row for row in rows if row[2] == "larceny" and row[0] == "Budapest" and row[3] == 2025] == [
        ("Budapest", "capital, region", "larceny", 2025, 10000),
    ]


def test_ksh_stadat_crime_perpetrators_facade_splits_two_line_headers(tmp_path: Path) -> None:
    rel = _local_facade("perpetrators_by_region", tmp_path, IGA0009)

    assert rel.columns == COLUMNS["perpetrators_by_region"]
    assert [str(t) for t in rel.types] == ["VARCHAR"] * 5 + ["INTEGER", "BIGINT"]
    rows = rel.order("age_group, territorial_unit, year, period").fetchall()
    assert len(rows) == 4 * 4
    assert {row[2] for row in rows} == {"Juveniles (aged 14–17 years)", "Total"}
    # The 2018 break: two periods with two measures share year 2018.
    assert [row for row in rows if row[0] == "Budapest" and row[2] == "Total"] == [
        ("Budapest", "capital, region", "Total", "perpetrators", "2017", 2017, 30000),
        ("Budapest", "capital, region", "Total", "perpetrators", "1st half 2018", 2018, 15000),
        ("Budapest", "capital, region", "Total", "perpetration incidents", "2nd half 2018", 2018, 17000),
        ("Budapest", "capital, region", "Total", "perpetration incidents", "2025", 2025, 37931),
    ]
    assert [row for row in rows if row[0] == "Total" and row[2].startswith("Juveniles") and row[5] == 2025] == [
        ("Total", "country", "Juveniles (aged 14–17 years)", "perpetration incidents", "2025", 2025, 8000),
    ]


def test_ksh_stadat_crime_tables_have_matching_validation_pairs() -> None:
    for table_id, table in _tables().items():
        ref = f"{NAMESPACE}.{table_id}"
        assert table["ref"] == ref
        assert list(table["columns_hint"]) == COLUMNS[table_id]
        assert table["rows_basis"] == "full"
        assert table["rows_estimate"] > 0
        assert table["ask_for"] and table["warnings"]

        (validation,) = table["validations"]
        assert validation["id"] == ref
        assert validation["release"] == "latest"
        assert validation["source_release_floats"] is True
        assert validation["compare"] == "exact"
        assert validation["order_by"]

        direct_sql = validation["direct_sql"]
        odd_sql = validation["odd_sql"]
        assert "read_csv" not in odd_sql
        assert "encoding" not in odd_sql
        assert f"FROM {ref}\n" in odd_sql
        assert "INSTALL httpfs; LOAD httpfs; INSTALL encodings; LOAD encodings;" in direct_sql
        assert f"read_csv('{_url(table_id)}', delim = ';', header = true, skip = 1," in direct_sql
        assert "encoding = 'windows-1250'" in direct_sql
        order_by = ", ".join(validation["order_by"])
        assert f"ORDER BY {order_by}" in direct_sql and f"ORDER BY {order_by}" in odd_sql
        assert f"LIMIT {validation['limit']};" in direct_sql and f"LIMIT {validation['limit']};" in odd_sql
        assert "2025" in odd_sql  # every pair proves the newest vintage


def test_ksh_stadat_crime_warnings_cover_series_breaks_and_additivity() -> None:
    tables = _tables()
    for table_id, table in tables.items():
        warnings = "\n".join(table["warnings"])
        assert "encodings extension" in warnings
        assert "rewritten in place" in warnings
        assert "TRY_CAST" in warnings or "parsed" in warnings
    for table_id in BY_REGION:
        warnings = "\n".join(tables[table_id]["warnings"])
        assert "Not additive across levels" in warnings
        assert "Budapest" in warnings and "Pest" in warnings
    for table_id in ("perpetrators_by_region", "victims_by_region", "judicial_summary"):
        assert "Series break in 2018" in "\n".join(tables[table_id]["warnings"])
    assert "eurostat.crime" in "\n".join(tables["judicial_summary"]["warnings"])
    assert "do not add up to it" in "\n".join(tables["registered_crimes_by_type"]["warnings"])
    assert "Stock, not flow" in "\n".join(tables["prison_inmates"]["warnings"])
    assert "latin-1" in "\n".join(tables["prison_inmates"]["warnings"])
