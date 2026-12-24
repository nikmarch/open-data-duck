from __future__ import annotations

import re
from pathlib import Path

import duckdb

from odd.registry import load_registry

ROW_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "statistik_at.population"
NAMESPACE = "odd.statistik_at_population.latest"
DATA_BASE = "https://data.statistik.gv.at/data/"
TABLE_ID = "population_municipality_age_sex"
# Statistik Austria dataset file(s) the facade reads, in read order.
DATASETS = ["OGD_bevstandjbab2002_BevStand_2026", "OGD_bevstandjbab2002_BevStand_2026_C-GRGEMAKT-0"]
COLUMNS = ["year", "sex", "municipality", "municipality_name", "state", "age", "population"]
# Statistik Austria source column codes as they appear in the raw CSV header.
SOURCE_HEADERS = {
    "C-A10-0": "VARCHAR", "C-C11-0": "VARCHAR", "C-GRGEMAKT-0": "VARCHAR", "C-GALTEJ112-0": "VARCHAR", "F-ISIS-1": "BIGINT",
}
VALIDATION_WHERE = "WHERE municipality IN ('60101', '90101') AND age IN (0, 100)"
VALIDATION_ORDER_BY = "ORDER BY municipality, sex, age"
BLOCKED_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
    "getvariable", "current_setting", "duckdb_settings", "duckdb_secrets",
}

GRGEMAKT_CODE_LIST = (
    "code;name;column2;en_name;de_desc;de_link;en_desc;en_link;de_syn;en_syn\r\n"
    "GRGEMAKT-10101;Eisenstadt <10101>;;;;;;;;\r\n"
    "GRGEMAKT-60101;Graz <60101>;;;;;;;;\r\n"
    "GRGEMAKT-90101;Wien 1.,Innere Stadt <90101>;;;;;;;;\r\n"
    "GRGEMAKT-92201;Wien 22.,Donaustadt <92201>;;;;;;;;\r\n"
    "GRGEMAKT-90001;Wien <90001>;;;;;;;;\r\n"
    "GRGEMAKT-0;Nicht klassifizierbar <0>;;;;;;;;\r\n"
)


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _table() -> dict:
    [table] = _source()["tables"]
    return table


def _discovery_rows() -> dict[str, tuple]:
    discover_sql = _source()["discovery"]["discover_sql"]
    rows = duckdb.connect().execute(discover_sql.rstrip().rstrip(";")).fetchall()
    return {row[0]: row for row in rows}


def _local_facade_sql(csv_paths: list[Path]) -> str:
    """Rewrite the discovery path so its remote read_csv calls read local files instead."""
    path = _discovery_rows()[TABLE_ID][2]
    for dataset, csv_path in zip(DATASETS, csv_paths):
        url = f"'{DATA_BASE}{dataset}.csv'"
        assert url in path, dataset
        path = path.replace(url, f"'{csv_path}'")
    return path


def test_statistik_at_population_is_a_keyless_cc_by_csv_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["authority"].startswith("Statistik Austria (Bundesanstalt Statistik Österreich)")
    assert "data.statistik.gv.at" in source["authority"]
    assert "Zentrales Melderegister" in source["authority"]
    # Same portal terms already accepted for statistik_at.trade and statistik_at.housing.
    assert source["license_url"] == "https://data.statistik.gv.at/web/?page=terms"
    assert source["attribution"].startswith("Source: Statistik Austria — data.statistik.gv.at")
    assert "CC BY 4.0" in source["attribution"]
    assert "Datenquelle: Statistik Austria — data.statistik.gv.at" in source["attribution"]
    assert "OGD_bevstandjbab2002_BevStand_2026" in source["attribution"]
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["release"]["latest"]["url"] == f"{DATA_BASE}OGD_bevstandjbab2002_BevStand_2026.csv"
    assert source["discovery"]["namespace"] == NAMESPACE
    assert [table["id"] for table in source["tables"]] == [TABLE_ID]
    for legacy_field in ("duckdb", "description", "homepage", "ai", "tags", "topics"):
        assert legacy_field not in source


def test_statistik_at_population_does_not_collide_with_sibling_statistik_at_sources() -> None:
    registry = load_registry(REGISTRY_PATH)
    siblings = [source for source in registry["sources"] if source["id"].startswith("statistik_at.") and source["id"] != SOURCE_ID]

    assert {source["id"] for source in siblings} >= {"statistik_at.trade", "statistik_at.housing"}
    for sibling in siblings:
        assert sibling["discovery"]["namespace"] != NAMESPACE
        assert _table()["ref"] not in {table["ref"] for table in sibling["tables"]}


def test_statistik_at_population_table_is_table_first() -> None:
    table = _table()

    assert table["ref"] == f"{NAMESPACE}.{TABLE_ID}"
    assert list(table["columns_hint"]) == COLUMNS
    assert table["rows_estimate"] > 0
    assert table["rows_basis"] == "full"
    assert ROW_DATE.fullmatch(table["rows_as_of"])
    assert table["ask_for"]
    warnings = "\n".join(table["warnings"])
    assert "Smoke sample on 2026-12-22" in warnings
    assert "Reader:" in warnings
    assert "delim ';'" in warnings
    assert "Overlap:" in warnings


def test_statistik_at_population_validation_pair_matches() -> None:
    table = _table()
    [validation] = table["validations"]

    assert validation["id"] == table["ref"]
    assert validation["release"] == "latest"
    assert validation["source_release_floats"] is True
    assert validation["compare"] == "exact"
    assert validation["order_by"] == ["municipality", "sex", "age"]
    assert validation["limit"] == 8
    for dataset in DATASETS:
        assert f"'{DATA_BASE}{dataset}.csv'" in validation["direct_sql"]
    assert "delim = ';', header = true" in validation["direct_sql"]
    assert validation["direct_sql"].startswith("INSTALL httpfs; LOAD httpfs;")
    for header, duck_type in SOURCE_HEADERS.items():
        assert f"'{header}': '{duck_type}'" in validation["direct_sql"], header
    assert "all_varchar = true" in validation["direct_sql"]
    assert f"FROM {table['ref']}" in validation["odd_sql"]
    assert "read_csv" not in validation["odd_sql"]
    assert "httpfs" not in validation["odd_sql"]
    for sql_field in ("direct_sql", "odd_sql"):
        sql = validation[sql_field]
        assert f"SELECT {', '.join(COLUMNS)}" in sql
        assert VALIDATION_WHERE in sql
        assert VALIDATION_ORDER_BY in sql
        assert "LIMIT 8" in sql


def test_statistik_at_population_discovery_is_safe_source_controlled_sql() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]

    assert not set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower())) & BLOCKED_TOKENS
    # Native validation rejects any semicolon, so the CSV delimiter is chr(59).
    assert discover_sql.count(";") == 1
    assert "chr(59)" in discover_sql
    assert "';'" not in discover_sql

    rows = _discovery_rows()
    assert list(rows) == [TABLE_ID]
    name, reader, path = rows[TABLE_ID]
    assert reader == "sql"
    assert ";" not in path
    assert not set(re.findall(r"[A-Za-z0-9_]+", path.lower())) & BLOCKED_TOKENS
    for dataset in DATASETS:
        assert f"'{DATA_BASE}{dataset}.csv'" in path
    assert "delim = chr(59), header = true" in path
    for header, duck_type in SOURCE_HEADERS.items():
        assert f"'{header}': '{duck_type}'" in path, header
    for column in COLUMNS:
        assert f" AS {column}" in path, column
    # The code list is joined once, on the raw 'GRGEMAKT-' code.
    assert path.count("OGD_bevstandjbab2002_BevStand_2026_C-GRGEMAKT-0.csv") == 1


def test_statistik_at_population_facade_converts_codes_and_joins_names(tmp_path: Path) -> None:
    # Semicolon delimiter, CRLF, code prefixes on every dimension; the age dimension
    # mixes the single-year codes GALTEJ112-n (= age n-1) with the five-year-group code
    # GALT5J100-21 for 100 and over.
    data_path = tmp_path / "OGD_bevstandjbab2002_BevStand_2026.csv"
    data_path.write_bytes(
        (
            "C-A10-0;C-C11-0;C-GRGEMAKT-0;C-GALTEJ112-0;F-ISIS-1\r\n"
            "A10-2026;C11-1;GRGEMAKT-60101;GALTEJ112-1;1466\r\n"
            "A10-2026;C11-2;GRGEMAKT-60101;GALTEJ112-1;1400\r\n"
            "A10-2026;C11-1;GRGEMAKT-60101;GALT5J100-21;13\r\n"
            "A10-2026;C11-2;GRGEMAKT-60101;GALT5J100-21;62\r\n"
            "A10-2026;C11-1;GRGEMAKT-60101;GALTEJ112-100;12\r\n"
            "A10-2026;C11-2;GRGEMAKT-90101;GALTEJ112-41;123\r\n"
            "A10-2026;C11-1;GRGEMAKT-10101;GALTEJ112-18;77\r\n"
        ).encode("utf-8")
    )
    codes_path = tmp_path / "OGD_bevstandjbab2002_BevStand_2026_C-GRGEMAKT-0.csv"
    codes_path.write_bytes(GRGEMAKT_CODE_LIST.encode("utf-8"))

    result = duckdb.connect().execute(
        f"SELECT * FROM ({_local_facade_sql([data_path, codes_path])}) ORDER BY municipality, sex, age"
    )

    assert [d[0] for d in result.description] == COLUMNS
    assert [d[1] for d in result.description] == ["INTEGER", "VARCHAR", "VARCHAR", "VARCHAR", "VARCHAR", "INTEGER", "BIGINT"]
    assert result.fetchall() == [
        (2026, "male", "10101", "Eisenstadt", "Burgenland", 17, 77),
        (2026, "female", "60101", "Graz", "Steiermark", 0, 1400),
        (2026, "female", "60101", "Graz", "Steiermark", 100, 62),
        (2026, "male", "60101", "Graz", "Steiermark", 0, 1466),
        (2026, "male", "60101", "Graz", "Steiermark", 99, 12),
        (2026, "male", "60101", "Graz", "Steiermark", 100, 13),
        (2026, "female", "90101", "Wien 1.,Innere Stadt", "Wien", 40, 123),
    ]


def test_statistik_at_population_hints_explain_vienna_age_and_latest_year_traps() -> None:
    table = _table()

    assert "A10-" in table["columns_hint"]["year"]
    assert "'male'" in table["columns_hint"]["sex"] and "'female'" in table["columns_hint"]["sex"]
    assert "No both-sexes total row" in table["columns_hint"]["sex"]
    assert "'60101' Graz" in table["columns_hint"]["municipality"]
    assert "23 districts" in table["columns_hint"]["municipality"]
    assert "no '90001'" in table["columns_hint"]["municipality"]
    assert "OGD_bevstandjbab2002_BevStand_2026_C-GRGEMAKT-0.csv" in table["columns_hint"]["municipality_name"]
    for state in ("Burgenland", "Kärnten", "Niederösterreich", "Oberösterreich", "Salzburg", "Steiermark", "Tirol", "Vorarlberg", "Wien"):
        assert f"'{state}'" in table["columns_hint"]["state"]
    assert "100 means 100 years and over" in table["columns_hint"]["age"]
    assert "GALT5J100-21" in table["columns_hint"]["age"]
    assert "zero cells are omitted" in table["columns_hint"]["population"]
    warnings = "\n".join(table["warnings"])
    assert "Latest year only" in warnings
    assert "2002-2025" in warnings
    assert "needs a registry update" in warnings
    assert "23 district rows" in warnings
    assert "no national or state total row" in warnings
    assert "9,215,956" in warnings and "2,040,914" in warnings
    assert "Zero cells are omitted" in warnings
    assert "'Wien <90001>'" in warnings
    assert "age n-1" in warnings
    assert "Styria 2015 reform" in warnings
    assert "dst.statbank.population" in warnings and "statistik_at.housing" in warnings
    assert "eurostat.dissemination-api" in warnings
