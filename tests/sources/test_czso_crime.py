from __future__ import annotations

import re
from pathlib import Path

import duckdb

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "czso.crime"
NAMESPACE = "odd.czso_crime.latest"
DATA_BASE = "https://data.csu.gov.cz/opendata/sady/"
LICENSE_URL = "https://csu.gov.cz/conditions_for_use_and_further_dissemination"
# ČSÚ dataset ids per facade table, in read order.
TABLES = {
    "registered_crime": {
        "datasets": ["KRI10"],
        "columns": ["year", "region_code", "region_name", "crime_class", "crime_class_name", "indicator_code", "indicator_name", "value"],
        "types": ["INTEGER", "VARCHAR", "VARCHAR", "VARCHAR", "VARCHAR", "VARCHAR", "VARCHAR", "DOUBLE"],
        "rows": 6796,
        "order_by": ["year", "region_code", "crime_class", "indicator_code"],
        "limit": 10,
    },
    "registered_crime_detail": {
        "datasets": ["KRI11", "KRI12", "KRI13", "KRI14", "KRI15"],
        "columns": ["year", "region_code", "region_name", "crime_family", "crime_class", "crime_class_name", "indicator_code", "indicator_name", "value"],
        "types": ["INTEGER", "VARCHAR", "VARCHAR", "VARCHAR", "VARCHAR", "VARCHAR", "VARCHAR", "VARCHAR", "DOUBLE"],
        "rows": 6573,
        "order_by": ["year", "indicator_code"],
        "limit": 6,
    },
    "prisoners": {
        "datasets": ["KRI20"],
        "columns": ["year", "region_code", "prisoner_status", "prisoner_status_name", "sex", "sex_name", "citizenship", "citizenship_name", "age_group", "age_group_name", "recidivism", "recidivism_name", "persons"],
        "types": ["INTEGER", "VARCHAR", "VARCHAR", "VARCHAR", "VARCHAR", "VARCHAR", "VARCHAR", "VARCHAR", "VARCHAR", "VARCHAR", "VARCHAR", "VARCHAR", "BIGINT"],
        "rows": 1260,
        "order_by": ["prisoner_status"],
        "limit": 4,
    },
    "convicted_persons": {
        "datasets": ["KRI24"],
        "columns": ["year", "region_code", "conviction_type", "conviction_type_name", "sex", "sex_name", "age_group", "age_group_name", "persons"],
        "types": ["INTEGER", "VARCHAR", "VARCHAR", "VARCHAR", "VARCHAR", "VARCHAR", "VARCHAR", "VARCHAR", "BIGINT"],
        "rows": 196,
        "order_by": ["conviction_type"],
        "limit": 3,
    },
}
# The class-code header differs per KRI1x file and KRI15 moves Území/Uz02 before the class columns.
CRIME_FAMILIES = {"KRI11": "100-199", "KRI12": "200-299", "KRI13": "300-599", "KRI14": "800-899", "KRI15": "600-699"}
BLOCKED_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
    "getvariable", "current_setting", "duckdb_settings", "duckdb_secrets",
}

KRI1X_HEADER = '"Ukazatel","IndicatorType","{label}","{code}","Území","Uz02","Roky","CasR","Hodnota","MJ_TEXT","MJ_SYMBOL"\r\n'
KRI15_HEADER = '"Ukazatel","IndicatorType","Území","Uz02","Registrovaný skutek","TSKKO","Roky","CasR","Hodnota","MJ_TEXT","MJ_SYMBOL"\r\n'
UNIT = '"četnostní jednotka","četnostní jednotka"'


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _tables() -> dict[str, dict]:
    return {table["id"]: table for table in _source()["tables"]}


def _discovery_rows() -> dict[str, tuple]:
    discover_sql = _source()["discovery"]["discover_sql"]
    rows = duckdb.connect().execute(discover_sql.rstrip().rstrip(";")).fetchall()
    return {row[0]: row for row in rows}


def _url(dataset: str) -> str:
    return f"{DATA_BASE}{dataset}/distribuce/csv"


def _local_facade_sql(table_id: str, csv_dir: Path) -> str:
    """Rewrite the discovery path so its remote read_csv calls read local files instead."""
    path = _discovery_rows()[table_id][2]
    for dataset in TABLES[table_id]["datasets"]:
        url = f"'{_url(dataset)}'"
        assert url in path, dataset
        path = path.replace(url, f"'{csv_dir / dataset}.csv'")
    return path


def test_czso_crime_is_a_keyless_cc_by_csv_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["authority"].startswith("Czech Statistical Office (Český statistický úřad, ČSÚ)")
    for publisher in ("Police of the Czech Republic", "Prison Service", "Ministry of Justice", "data.gov.cz"):
        assert publisher in source["authority"], publisher
    # Same ČSÚ terms already accepted for czso.trade and czso.cpi.
    assert source["license_url"] == LICENSE_URL
    assert source["attribution"].startswith("Source: Czech Statistical Office (ČSÚ)")
    assert "KRI10-KRI15" in source["attribution"]
    assert "KRI20" in source["attribution"] and "KRI24" in source["attribution"]
    assert "CC BY 4.0" in source["attribution"]
    assert LICENSE_URL in source["attribution"]
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert "auth" not in source
    assert source["release"]["latest"]["url"] == _url("KRI10")
    assert source["discovery"]["namespace"] == NAMESPACE
    assert list(_tables()) == list(TABLES)
    for legacy_field in ("duckdb", "description", "homepage", "ai", "tags", "topics"):
        assert legacy_field not in source


def test_czso_crime_does_not_collide_with_sibling_czso_sources() -> None:
    registry = load_registry(REGISTRY_PATH)
    siblings = [source for source in registry["sources"] if source["id"].startswith(("czso.", "csu.")) and source["id"] != SOURCE_ID]

    assert {source["id"] for source in siblings} >= {"czso.trade", "czso.cpi", "csu.volby_ps"}
    refs = {table["ref"] for table in _tables().values()}
    for sibling in siblings:
        assert sibling["discovery"]["namespace"] != NAMESPACE
        assert not refs & {table["ref"] for table in sibling["tables"]}


def test_czso_crime_tables_are_table_first() -> None:
    for table_id, table in _tables().items():
        expected = TABLES[table_id]
        assert table["ref"] == f"{NAMESPACE}.{table_id}"
        assert list(table["columns_hint"]) == expected["columns"]
        assert table["rows_estimate"] == expected["rows"]
        assert table["rows_basis"] == "full"
        assert table["rows_as_of"] == "2026-12-23"
        assert table["ask_for"]
        warnings = "\n".join(table["warnings"])
        assert "Smoke sample on 2026-12-23" in warnings
        assert "Reader:" in warnings
        assert "refreshed in place" in warnings
        for dataset in expected["datasets"]:
            assert dataset in table["description"] or dataset in warnings, (table_id, dataset)


def test_czso_crime_warns_about_long_indicators_and_total_rows() -> None:
    tables = _tables()
    for table_id in ("registered_crime", "registered_crime_detail"):
        warnings = "\n".join(tables[table_id]["warnings"])
        assert "filter indicator_code" in warnings
        assert "6068" in tables[table_id]["columns_hint"]["indicator_code"]
        assert "10121" in tables[table_id]["columns_hint"]["indicator_code"]
        assert "eurostat.crime" in warnings or "eurostat.crime" in "\n".join(tables["registered_crime"]["warnings"])
    registered = "\n".join(tables["registered_crime"]["warnings"])
    assert "sum of the 14 regions" in registered
    assert "never rebuild them from classes" in registered
    assert "'900-999'" in registered
    detail = "\n".join(tables["registered_crime_detail"]["warnings"])
    assert "crime_class = crime_family" in detail
    assert "Czechia only" in detail
    assert "TSKKN, TSKKM, TSKKMJ, TSKKH, TSKKO" in detail
    for table_id in ("prisoners", "convicted_persons"):
        warnings = "\n".join(tables[table_id]["warnings"])
        assert "'0' total" in warnings
        assert "not fully crossed" in warnings or "only at sex '0'" in warnings
    assert "31 December" in "\n".join(tables["prisoners"]["warnings"])
    assert "'410015410017000'" in tables["prisoners"]["columns_hint"]["age_group"]


def test_czso_crime_validation_pairs_match_their_tables() -> None:
    for table_id, table in _tables().items():
        expected = TABLES[table_id]
        [validation] = table["validations"]

        assert validation["id"] == table["ref"]
        assert validation["release"] == "latest"
        assert validation["source_release_floats"] is True
        assert validation["compare"] == "exact"
        assert validation["order_by"] == expected["order_by"]
        assert validation["limit"] == expected["limit"]
        assert validation["direct_sql"].startswith("LOAD httpfs;")
        assert f"'{_url(expected['datasets'][0])}'" in validation["direct_sql"]
        assert "header = true, quote = '\"', escape = '\"'" in validation["direct_sql"]
        assert "columns = {" in validation["direct_sql"]
        assert f"FROM {table['ref']}" in validation["odd_sql"]
        assert "read_csv" not in validation["odd_sql"]
        assert "httpfs" not in validation["odd_sql"]
        for sql_field in ("direct_sql", "odd_sql"):
            sql = validation[sql_field]
            assert "2025" in sql or "2024" in sql
            assert f"ORDER BY {', '.join(expected['order_by'])}" in sql
            assert sql.rstrip().endswith(f"LIMIT {expected['limit']};")


def test_czso_crime_discovery_is_safe_source_controlled_sql() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]

    assert not set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower())) & BLOCKED_TOKENS
    assert discover_sql.count(";") == 1
    assert discover_sql.count("AS path") == len(TABLES)

    rows = _discovery_rows()
    assert list(rows) == list(TABLES)
    for table_id, expected in TABLES.items():
        name, reader, path = rows[table_id]
        assert reader == "sql"
        assert ";" not in path
        assert not set(re.findall(r"[A-Za-z0-9_]+", path.lower())) & BLOCKED_TOKENS
        for dataset in expected["datasets"]:
            assert path.count(f"'{_url(dataset)}'") == 1, (table_id, dataset)
        assert path.count("read_csv(") == len(expected["datasets"])
        assert path.count("header = true, quote = '\"', escape = '\"'") == len(expected["datasets"])
        # Every code column is typed as text so '203000' and the 15-digit age codes stay codes.
        for column in expected["columns"]:
            if column in ("year", "value", "persons", "crime_family"):
                continue
            assert f"'{column}': 'VARCHAR'" in path, (table_id, column)
        assert "'year': 'INTEGER'" in path
        assert "'value': 'DOUBLE'" in path
    detail = rows["registered_crime_detail"][2]
    assert detail.count(" UNION ALL ") == 4
    for family in CRIME_FAMILIES.values():
        assert f"'{family}' AS crime_family" in detail
    for table_id in ("prisoners", "convicted_persons"):
        assert "CAST(value AS BIGINT) AS persons" in rows[table_id][2]


def _kri1x_csv(label: str, code: str, rows: list[tuple]) -> bytes:
    body = KRI1X_HEADER.format(label=label, code=code)
    for indicator_name, indicator, class_name, klass, area_name, area, year, value in rows:
        body += f'"{indicator_name}","{indicator}","{class_name}","{klass}","{area_name}","{area}","{year}","{year}","{value}",{UNIT}\r\n'
    return body.encode("utf-8")


def _kri15_csv(rows: list[tuple]) -> bytes:
    body = KRI15_HEADER
    for indicator_name, indicator, class_name, klass, area_name, area, year, value in rows:
        body += f'"{indicator_name}","{indicator}","{area_name}","{area}","{class_name}","{klass}","{year}","{year}","{value}",{UNIT}\r\n'
    return body.encode("utf-8")


def test_czso_crime_registered_crime_facade_renames_and_types_the_czech_csv(tmp_path: Path) -> None:
    (tmp_path / "KRI10.csv").write_bytes(_kri1x_csv(
        "Takticko statistická klasifikace kriminality Police ČR", "TSKKC",
        [
            ("Počet registrovaných skutků", "6068", "Celková kriminalita", "0-999", "Česko", "CZ", 2025, "170051.0"),
            ("Počet objasněných skutků", "6065", "Celková kriminalita", "0-999", "Česko", "CZ", 2025, "76827.0"),
            ("Počet registrovaných skutků na 100 000 obyvatel", "10121", "Celková kriminalita", "0-999", "Česko", "CZ", 2025, "1561.3669138334"),
            ("Počet registrovaných skutků", "6068", "Násilná kriminalita", "100-199", "Hlavní město Praha", "CZ010", "2025", "1609.0"),
        ],
    ))

    result = duckdb.connect().execute(
        f"SELECT * FROM ({_local_facade_sql('registered_crime', tmp_path)}) ORDER BY region_code, crime_class, indicator_code"
    )

    assert [d[0] for d in result.description] == TABLES["registered_crime"]["columns"]
    assert [d[1] for d in result.description] == TABLES["registered_crime"]["types"]
    assert result.fetchall() == [
        (2025, "CZ", "Česko", "0-999", "Celková kriminalita", "10121", "Počet registrovaných skutků na 100 000 obyvatel", 1561.3669138334),
        (2025, "CZ", "Česko", "0-999", "Celková kriminalita", "6065", "Počet objasněných skutků", 76827.0),
        (2025, "CZ", "Česko", "0-999", "Celková kriminalita", "6068", "Počet registrovaných skutků", 170051.0),
        (2025, "CZ010", "Hlavní město Praha", "100-199", "Násilná kriminalita", "6068", "Počet registrovaných skutků", 1609.0),
    ]


def test_czso_crime_detail_facade_unions_five_files_with_differing_class_columns(tmp_path: Path) -> None:
    sample = {
        "KRI11": ("TSKKN", ("Vraždy", "9", 156.0)),
        "KRI12": ("TSKKM", ("Znásilnění", "201", 1000.0)),
        "KRI13": ("TSKKMJ", ("Podvod", "511", 2000.0)),
        "KRI14": ("TSKKH", ("Zkrácení daně", "819", 3000.0)),
    }
    for dataset, (code_column, (class_name, klass, value)) in sample.items():
        (tmp_path / f"{dataset}.csv").write_bytes(_kri1x_csv(
            "Registrovaný skutek", code_column,
            [("Počet registrovaných skutků", "6068", class_name, klass, "Česko", "CZ", 2025, f"{value}")],
        ))
    # KRI15 has Území/Uz02 before the class columns; a positional schema must still land the right values.
    (tmp_path / "KRI15.csv").write_bytes(_kri15_csv([
        ("Počet registrovaných skutků", "6068", "Nedovolená výroba, držení a šíření drog", "7", "Česko", "CZ", 2025, "4000.0"),
        ("Počet registrovaných skutků", "6068", "Ostatní obecná kriminalita", "600-699", "Hlavní město Praha", "CZ010", 2025, "5000.0"),
    ]))

    result = duckdb.connect().execute(
        f"SELECT * FROM ({_local_facade_sql('registered_crime_detail', tmp_path)}) ORDER BY crime_family, region_code, crime_class"
    )

    assert [d[0] for d in result.description] == TABLES["registered_crime_detail"]["columns"]
    assert [d[1] for d in result.description] == TABLES["registered_crime_detail"]["types"]
    assert result.fetchall() == [
        (2025, "CZ", "Česko", "100-199", "9", "Vraždy", "6068", "Počet registrovaných skutků", 156.0),
        (2025, "CZ", "Česko", "200-299", "201", "Znásilnění", "6068", "Počet registrovaných skutků", 1000.0),
        (2025, "CZ", "Česko", "300-599", "511", "Podvod", "6068", "Počet registrovaných skutků", 2000.0),
        (2025, "CZ", "Česko", "600-699", "7", "Nedovolená výroba, držení a šíření drog", "6068", "Počet registrovaných skutků", 4000.0),
        (2025, "CZ010", "Hlavní město Praha", "600-699", "600-699", "Ostatní obecná kriminalita", "6068", "Počet registrovaných skutků", 5000.0),
        (2025, "CZ", "Česko", "800-899", "819", "Zkrácení daně", "6068", "Počet registrovaných skutků", 3000.0),
    ]


def test_czso_crime_prisoners_facade_keeps_codes_as_text_and_counts_persons(tmp_path: Path) -> None:
    header = (
        '"Ukazatel","IndicatorType","Věková skupina","VEKSKUPK","Recidiva","DRUHOSTRESTRIZV","Občanství","STOBCANK",'
        '"Status vězně","DRUHVEZNE","Pohlaví","POHLK","Roky","CasR","Území","Uz0","Hodnota","MJ_TEXT","MJ_SYMBOL"\r\n'
    )
    rows = [
        ("Celkem", "0", "Celkem", "0", "Celkem", "0", "Vězněné osoby celkem", "0", "Celkem", "0", 2025, "19359.0"),
        ("Celkem", "0", "Celkem", "0", "Celkem", "0", "Chovanci v zabezpečovací detenci", "40", "Celkem", "0", 2025, "118.0"),
        ("65 let a více", "410065799999000", "Celkem", "0", "Občané ČR", "203000", "Odsouzení ve výkonu trestu odnětí svobody", "30", "Ženy", "2", 2025, "42.0"),
    ]
    body = header + "".join(
        f'"Počet vězněných osob","6071","{age_name}","{age}","{rec_name}","{rec}","{cit_name}","{cit}","{status_name}","{status}",'
        f'"{sex_name}","{sex}","{year}","{year}","Česko","CZ","{value}","osoba","os."\r\n'
        for age_name, age, rec_name, rec, cit_name, cit, status_name, status, sex_name, sex, year, value in rows
    )
    (tmp_path / "KRI20.csv").write_bytes(body.encode("utf-8"))

    result = duckdb.connect().execute(
        f"SELECT * FROM ({_local_facade_sql('prisoners', tmp_path)}) ORDER BY prisoner_status, sex"
    )

    assert [d[0] for d in result.description] == TABLES["prisoners"]["columns"]
    assert [d[1] for d in result.description] == TABLES["prisoners"]["types"]
    assert result.fetchall() == [
        (2025, "CZ", "0", "Vězněné osoby celkem", "0", "Celkem", "0", "Celkem", "0", "Celkem", "0", "Celkem", 19359),
        (2025, "CZ", "30", "Odsouzení ve výkonu trestu odnětí svobody", "2", "Ženy", "203000", "Občané ČR", "410065799999000", "65 let a více", "0", "Celkem", 42),
        (2025, "CZ", "40", "Chovanci v zabezpečovací detenci", "0", "Celkem", "0", "Celkem", "0", "Celkem", "0", "Celkem", 118),
    ]


def test_czso_crime_convicted_persons_facade_keeps_codes_as_text_and_counts_persons(tmp_path: Path) -> None:
    header = (
        '"Ukazatel","IndicatorType","Pohlaví","POHLK","Věková skupina","VEKSKUPK","Typ odsouzené osoby","DRUHOSTRESTRIZ",'
        '"Území","Uz0","Roky","CasR","Hodnota","MJ_TEXT","MJ_SYMBOL"\r\n'
    )
    rows = [
        ("Celkem", "0", "Celkem", "0", "Odsouzené osoby celkem", "0", 2025, "47980.0"),
        ("Celkem", "0", "Celkem", "0", "Recidivisté - opakovaně odsouzení", "22", 2025, "31001.0"),
        ("Ženy", "2", "15-17 let", "410015410017000", "Odsouzené osoby celkem", "0", 2025, "77.0"),
    ]
    body = header + "".join(
        f'"Odsouzené osoby","6067","{sex_name}","{sex}","{age_name}","{age}","{type_name}","{ctype}","Česko","CZ","{year}","{year}","{value}","osoba","os."\r\n'
        for sex_name, sex, age_name, age, type_name, ctype, year, value in rows
    )
    (tmp_path / "KRI24.csv").write_bytes(body.encode("utf-8"))

    result = duckdb.connect().execute(
        f"SELECT * FROM ({_local_facade_sql('convicted_persons', tmp_path)}) ORDER BY conviction_type, sex"
    )

    assert [d[0] for d in result.description] == TABLES["convicted_persons"]["columns"]
    assert [d[1] for d in result.description] == TABLES["convicted_persons"]["types"]
    assert result.fetchall() == [
        (2025, "CZ", "0", "Odsouzené osoby celkem", "0", "Celkem", "0", "Celkem", 47980),
        (2025, "CZ", "0", "Odsouzené osoby celkem", "2", "Ženy", "410015410017000", "15-17 let", 77),
        (2025, "CZ", "22", "Recidivisté - opakovaně odsouzení", "0", "Celkem", "0", "Celkem", 31001),
    ]
