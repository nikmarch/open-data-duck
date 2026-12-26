from __future__ import annotations

import re
from pathlib import Path

import duckdb

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "czso.housing"
NAMESPACE = "odd.czso_housing.latest"
DATASETS = {
    "realized_prices": "CEN0402",
    "price_indices": "CEN0401",
    "completed_dwellings": "STAV799",
}
BLOCKED_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
}

PRICES_CSV = """\
"Ukazatel","IndicatorType","Počet obyvatel obce","VELSKUPOBC","Území-Stát","Uz023h22.STAT","Území-Kraj","Uz023h22.KRAJ","Území-Okres","Uz023h22.OKRES","Druh nemovitosti","REPRCENNEM","Roční a 3-letá období","CAS1R3R1","Hodnota"
"Cena","7432","Celkem","0","Česko","CZ","","","","","Rodinné domy [Kč/m2]","10302","2025","2025","56066"
"Cena","7432","Celkem","0","Česko","CZ","Hlavní město Praha","CZ010","","","Byty [Kč/m2]","10602","2025","2025","131520"
"Cena","7432","do 1 999 obyv.","399999632000000","Česko","CZ","Středočeský kraj","CZ020","Benešov","CZ0201","Byty [Kč/m2]","10602","2022-2024","2022-2024","40000"
"""
INDICES_CSV = """\
"Ukazatel","IndicatorType","Druh nemovitosti","REPRCENNEM4","Typ údaje","TYPUDAJENEM","Území-Stát","UZ02HN.STAT","Území-Kraj","UZ02HN.KRAJ","Roky, čtvrtletí-Rok","CASRQ2.CAS_R","Roky, čtvrtletí-Čtvrtletí","CASRQ2.CAS_Q","Hodnota"
"Index","6144","Byty","10602","Meziroční index","IR","Česko","CZ","","","2025","2025","4. čtvrtletí 2025","2025-Q4","111.4"
"Index","6144","Byty","10602","Meziroční index","IR","ČR bez Prahy","2","","","2025","2025","","","110"
"Index","6144","Rodinné domy","10302","Bazický index (2015 = 100)","IZ2015","ČR bez Prahy","2","Hlavní město Praha","CZ010","2015","2015","","","100"
"""
COMPLETIONS_CSV = """\
"Ukazatel","IndicatorType","Všechna území ","UZ24596C","Roky","CasR","Hodnota","MJ_TEXT","MJ_SYMBOL"
"Dokončené byty","3103","Hlavní město Praha","CZ010","2025","2025","5325.0","četnostní jednotka","četnostní jednotka"
"Dokončené byty","3103","Praha 1","1101","2025","2025","10.0","četnostní jednotka","četnostní jednotka"
"Dokončené byty","3103","Brno","6203","2025","2025","1584.0","četnostní jednotka","četnostní jednotka"
"Dokončené byty","3103","Praha (okr. Praha)","554782","2025","2025","5325.0","četnostní jednotka","četnostní jednotka"
"Dokončené byty","3103","Praha 1","500054","2025","2025","10.0","četnostní jednotka","četnostní jednotka"
"""


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _url(dataset: str) -> str:
    return f"https://data.csu.gov.cz/opendata/sady/{dataset}/distribuce/csv"


def _discovery_paths() -> dict[str, str]:
    rows = duckdb.connect().execute(_source()["discovery"]["discover_sql"]).fetchall()
    assert all(reader == "sql" for _, reader, _ in rows)
    return {name: path for name, _, path in rows}


def _read_fixture(table_id: str, body: str, tmp_path: Path) -> tuple[list[str], list[tuple]]:
    """Run the facade SQL with its remote CSV replaced by a local fixture."""
    csv_path = tmp_path / f"{table_id}.csv"
    csv_path.write_bytes(body.replace("\n", "\r\n").encode("utf-8"))
    path = _discovery_paths()[table_id]
    url = f"'{_url(DATASETS[table_id])}'"
    assert path.count(url) == 1
    result = duckdb.connect().execute(path.replace(url, f"'{csv_path}'"))
    columns = [column[0] for column in result.description]
    return columns, result.fetchall()


def test_czso_housing_is_a_keyless_cc_by_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["categories"] == ["property-housing"]
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert "auth" not in source
    assert source["license_url"] == "https://csu.gov.cz/conditions_for_use_and_further_dissemination"
    assert "CC BY 4.0" in source["attribution"]
    assert source["discovery"]["namespace"] == NAMESPACE
    assert [table["id"] for table in source["tables"]] == list(DATASETS)


def test_czso_housing_discovery_is_safe_source_controlled_sql() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]

    assert not set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower())) & BLOCKED_TOKENS
    assert list(_discovery_paths()) == list(DATASETS)


def test_czso_housing_validation_pairs_match_their_tables() -> None:
    for table in _source()["tables"]:
        assert table["ref"] == f"{NAMESPACE}.{table['id']}"
        (validation,) = table["validations"]
        assert validation["id"] == table["ref"]
        assert validation["compare"] == "exact"
        assert f"'{_url(DATASETS[table['id']])}'" in validation["direct_sql"]
        assert f"FROM {table['ref']}" in validation["odd_sql"]


def test_czso_housing_prices_derive_level_and_period_type(tmp_path: Path) -> None:
    columns, rows = _read_fixture("realized_prices", PRICES_CSV, tmp_path)

    assert columns == list(_source()["tables"][0]["columns_hint"])
    assert rows == [
        ("2025", "year", "state", None, None, None, None, "0", "Celkem", "10302", "Rodinné domy [Kč/m2]", "family houses", 56066),
        ("2025", "year", "region", "CZ010", "Hlavní město Praha", None, None, "0", "Celkem", "10602", "Byty [Kč/m2]", "flats", 131520),
        ("2022-2024", "three_year", "district", "CZ020", "Středočeský kraj", "CZ0201", "Benešov", "399999632000000", "do 1 999 obyv.", "10602", "Byty [Kč/m2]", "flats", 40000),
    ]


def test_czso_housing_indices_separate_czechia_from_czechia_without_prague(tmp_path: Path) -> None:
    columns, rows = _read_fixture("price_indices", INDICES_CSV, tmp_path)

    assert columns == list(_source()["tables"][1]["columns_hint"])
    assert rows == [
        ("2025-Q4", "quarter", 2025, "2025-Q4", "state", None, None, "10602", "Byty", "flats", "IR", "Meziroční index", 111.4),
        ("2025", "year", 2025, None, "state_excluding_prague", None, None, "10602", "Byty", "flats", "IR", "Meziroční index", 110.0),
        # The publisher nests Prague under "Czechia excluding Prague"; it is still a region row.
        ("2015", "year", 2015, None, "region", "CZ010", "Hlavní město Praha", "10302", "Rodinné domy", "family houses", "IZ2015", "Bazický index (2015 = 100)", 100.0),
    ]


def test_czso_housing_completions_label_every_territory_level(tmp_path: Path) -> None:
    columns, rows = _read_fixture("completed_dwellings", COMPLETIONS_CSV, tmp_path)

    assert columns == list(_source()["tables"][2]["columns_hint"])
    assert rows == [
        (2025, "region", "CZ010", "Hlavní město Praha", 5325),
        (2025, "prague_admin_district", "1101", "Praha 1", 10),
        (2025, "orp", "6203", "Brno", 1584),
        (2025, "municipality", "554782", "Praha (okr. Praha)", 5325),
        (2025, "prague_city_part", "500054", "Praha 1", 10),
    ]
