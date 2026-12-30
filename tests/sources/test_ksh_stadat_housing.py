from __future__ import annotations

import re
from pathlib import Path

import duckdb
import pytest

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "ksh.stadat.housing"
NAMESPACE = "odd.ksh_stadat_housing.latest"
BASE = "https://www.ksh.hu/stadat_files/lak/en"
FILES = {
    "sales_annual": "lak0015",
    "sales_quarterly": "lak0037",
    "sales_by_region": "lak0026",
    "price_per_m2_by_settlement": "lak0025",
    "price_per_m2_by_building": "lak0028",
    "price_index_quarterly": "lak0036",
    "homes_built_by_county": "lak0022",
    "permits_by_county": "lak0020",
}
BLOCKED_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
    "getvariable", "current_setting", "duckdb_settings", "duckdb_secrets",
}

# Minimal fixtures with the real STADAT layouts: title row, header, stacked
# blocks, space thousands separators, decimal commas, '..' and the en dash.
FIXTURES = {
    "sales_annual": (
        "18.1.1.15. Number of housing transactions;;;\r\n"
        "Year;Second hand dwellings;New dwellings;Total\r\n"
        "2007;184 767;6 403;191 170\r\n"
        "2026;59 099;4 931;64 030\r\n"
    ),
    "sales_quarterly": (
        "18.2.1.9. Number of housing transactions by quarter years;;;;\r\n"
        "Year;Quarters;Second hand dwellings;New dwellings;Total\r\n"
        "2025;Q1;33 816;2 801;36 617\r\n"
        ";Q2;33 865;2 210;36 075\r\n"
        "2026;Q1;32 263;2 462;34 725\r\n"
        ";Q2;;;\r\n"
    ),
    "sales_by_region": (
        "18.1.2.10. Number of housing transactions by region;;;\r\n"
        "Region;Settlement type;2011;2012\r\n"
        "Second-hand dwellings;;;\r\n"
        "Southern Great Plain;villages;2 934;2 766\r\n"
        "New dwellings;;;\r\n"
        "Southern Great Plain;villages;4;\u2013\r\n"
    ),
    "price_per_m2_by_settlement": (
        "18.1.2.9. Mean price per sqm;;;\r\n"
        "Region;Settlement type;2007;2025\r\n"
        "Second-hand dwellings;;;\r\n"
        "Budapest;capital;266;1 207\r\n"
        "New dwellings;;;\r\n"
        "Pest;villages;..;875\r\n"
    ),
    "price_per_m2_by_building": (
        "18.1.2.12. Mean price per sqm;;;\r\n"
        "Region;Building type;2007;2025\r\n"
        "Second-hand dwellings;;;\r\n"
        "Budapest;condominium;267;1 270\r\n"
        "New dwellings;;;\r\n"
        "Budapest;housing estate;..;..\r\n"
    ),
    "price_index_quarterly": (
        "18.2.1.8. Housing price indices by quarter years;;;;;;;;\r\n"
        "Year;Quarters;a;b;c;d;e;f;g\r\n"
        "2025 = 100.0%;;;;;;;;\r\n"
        "2025;Q1;102,6;94,2;96,6;104,7;96,2;100,7;94,4\r\n"
        ";Q2;95,1;95,9;91,2;102,5;101,0;103,5;96,5\r\n"
        ";Q3;;;;;;;\r\n"
        "Corresponding period of the previous year= 100.0%;;;;;;;;\r\n"
        "2025;Q1;99,8;117,8;117,6;106,7;111,6;119,2;117,2\r\n"
    ),
    "homes_built_by_county": (
        "18.1.2.6. Dwelling construction and cessation;;;\r\n"
        "Name of territorial units;Level of territorial units;2000;2013\r\n"
        "Built dwellings per thousand inhabitants;;;\r\n"
        "Gy\u0151r-Moson-Sopron;county;3,0;2,1\r\n"
        "Number of ceased dwellings ;;;\r\n"
        "N\u00f3gr\u00e1d ;county;1 074;\u2013\r\n"
    ),
    "permits_by_county": (
        "18.1.2.4. Issued construction permits;;;\r\n"
        "Name of territorial units;Level of territorial units;2000;2021\r\n"
        "Issued dwelling construction permits;;;\r\n"
        "Budapest;capital, region;9 091;1034\r\n"
        "Basic floor space of non-residential buildings to be constructed, thousand m2;;;\r\n"
        "Pest;county, region;1 027; 804 \r\n"
    ),
}
EXPECTED = {
    "sales_annual": [(2007, 184767, 6403, 191170), (2026, 59099, 4931, 64030)],
    # Year filled down; the empty future quarter is dropped.
    "sales_quarterly": [
        (2025, 1, 33816, 2801, 36617),
        (2025, 2, 33865, 2210, 36075),
        (2026, 1, 32263, 2462, 34725),
    ],
    # The dash means none sold, so it is 0.
    "sales_by_region": [
        ("Southern Great Plain", "villages", "new", 2011, 4),
        ("Southern Great Plain", "villages", "new", 2012, 0),
        ("Southern Great Plain", "villages", "second-hand", 2011, 2934),
        ("Southern Great Plain", "villages", "second-hand", 2012, 2766),
    ],
    # '..' means not available, so it is NULL.
    "price_per_m2_by_settlement": [
        ("Budapest", "capital", "second-hand", 2007, 266),
        ("Budapest", "capital", "second-hand", 2025, 1207),
        ("Pest", "villages", "new", 2007, None),
        ("Pest", "villages", "new", 2025, 875),
    ],
    "price_per_m2_by_building": [
        ("Budapest", "condominium", "second-hand", 2007, 267),
        ("Budapest", "condominium", "second-hand", 2025, 1270),
        ("Budapest", "housing estate", "new", 2007, None),
        ("Budapest", "housing estate", "new", 2025, None),
    ],
    "price_index_quarterly": [
        ("2025", 2025, 1, 102.6, 94.2, 96.6, 104.7, 96.2, 100.7, 94.4),
        ("2025", 2025, 2, 95.1, 95.9, 91.2, 102.5, 101.0, 103.5, 96.5),
        ("corresponding period of the previous year", 2025, 1, 99.8, 117.8, 117.6, 106.7, 111.6, 119.2, 117.2),
    ],
    "homes_built_by_county": [
        ("Győr-Moson-Sopron", "county", "built dwellings per thousand inhabitants", 2000, 3.0),
        ("Győr-Moson-Sopron", "county", "built dwellings per thousand inhabitants", 2013, 2.1),
        ("Nógrád", "county", "number of ceased dwellings", 2000, 1074.0),
        ("Nógrád", "county", "number of ceased dwellings", 2013, 0.0),
    ],
    "permits_by_county": [
        ("Budapest", "capital, region", "issued dwelling construction permits", 2000, 9091.0),
        ("Budapest", "capital, region", "issued dwelling construction permits", 2021, 1034.0),
        ("Pest", "county, region",
         "basic floor space of non-residential buildings to be constructed, thousand m2", 2000, 1027.0),
        ("Pest", "county, region",
         "basic floor space of non-residential buildings to be constructed, thousand m2", 2021, 804.0),
    ],
}


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _tables() -> dict[str, dict]:
    return {table["id"]: table for table in _source()["tables"]}


def _paths() -> dict[str, tuple[str, str]]:
    discover_sql = _source()["discovery"]["discover_sql"]
    rows = duckdb.connect().execute(discover_sql.rstrip().rstrip(";")).fetchall()
    return {name: (reader, path) for name, reader, path in rows}


def _url(table_id: str) -> str:
    return f"{BASE}/{FILES[table_id]}.csv"


def test_ksh_stadat_housing_source_contract() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["categories"] == ["property-housing"]
    assert source["geography"] == [{"level": "country", "code": "HU"}]
    assert source["license_url"] == "https://www.ksh.hu/copyright_hungarian_central_statistical_office"
    assert "Creative Commons Attribution 4.0" in source["attribution"]
    assert "Changes:" in source["attribution"]
    assert source["requirements"] == {"duckdb_extensions": ["httpfs", "encodings"]}
    assert source["discovery"]["namespace"] == NAMESPACE
    assert list(_tables()) == list(FILES)


def test_ksh_stadat_housing_discovery_is_safe_source_controlled_sql() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]
    # The native validator splits on non-alphanumerics and rejects inner semicolons.
    assert not set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower())) & BLOCKED_TOKENS
    assert discover_sql.count(";") == 1

    paths = _paths()
    assert list(paths) == list(FILES)
    for table_id, (reader, path) in paths.items():
        assert reader == "sql"
        assert path.count("read_csv(") == 1
        assert f"read_csv('{_url(table_id)}', delim = chr(59)" in path
        assert "encoding = 'windows-1250'" in path


@pytest.mark.parametrize("table_id", list(FILES))
def test_ksh_stadat_housing_facade_parses_stadat_layout(table_id: str, tmp_path: Path) -> None:
    csv_path = tmp_path / f"{FILES[table_id]}.csv"
    csv_path.write_bytes(FIXTURES[table_id].encode("windows-1250"))
    _, path = _paths()[table_id]
    connection = duckdb.connect()
    connection.execute("INSTALL encodings; LOAD encodings;")
    rel = connection.sql(path.replace(_url(table_id), str(csv_path)))

    assert rel.columns == list(_tables()[table_id]["columns_hint"])
    assert rel.order("ALL").fetchall() == EXPECTED[table_id]


def test_ksh_stadat_housing_tables_have_matching_validation_pairs() -> None:
    for table_id, table in _tables().items():
        ref = f"{NAMESPACE}.{table_id}"
        assert table["ref"] == ref
        assert table["rows_estimate"] > 0
        (validation,) = table["validations"]
        assert validation["id"] == ref
        assert validation["compare"] == "exact"
        assert _url(table_id) in validation["direct_sql"]
        assert "read_csv" not in validation["odd_sql"]
        assert f"FROM {ref}\n" in validation["odd_sql"]


def test_ksh_stadat_housing_warnings_cover_known_traps() -> None:
    warnings = {table_id: "\n".join(table["warnings"]) for table_id, table in _tables().items()}

    assert "newest year can be partial" in warnings["sales_annual"]
    assert "Not additive" in warnings["sales_by_region"]
    assert "pure price change" in warnings["price_per_m2_by_settlement"]
    assert "filter to one index_base" in warnings["price_index_quarterly"]
    assert "one level before summing" in warnings["homes_built_by_county"]
    assert "Likely publisher error in 2000" in warnings["permits_by_county"]
