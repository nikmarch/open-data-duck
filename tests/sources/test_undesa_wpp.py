from __future__ import annotations

import json
from pathlib import Path

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "undesa.wpp"
TABLE_REF = "odd.un_wpp.x2024.total_population_by_sex"
CSV_URL = (
    "https://population.un.org/wpp/assets/Excel%20Files/1_Indicator%20(Standard)/CSV_FILES/"
    "WPP2024_TotalPopulationBySex.csv.gz"
)
SELECTED_COLUMNS = [
    "LocID",
    "ISO3_code",
    "Location",
    "Variant",
    "Time",
    "PopMale",
    "PopFemale",
    "PopTotal",
    "PopDensity",
]


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def test_undesa_wpp_declares_fixed_2024_gzip_csv_facade() -> None:
    source = _source()
    table = source["tables"][0]
    validation = table["validations"][0]

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["license_url"] == "https://creativecommons.org/licenses/by/3.0/igo/"
    assert "World Population Prospects 2024" in source["attribution"]
    assert source["release"]["latest"]["method"] == "static-wpp-2024-gzip-csv"
    assert source["release"]["latest"]["url"] == CSV_URL
    assert source["release"]["latest"]["source_release"] == "2024"
    assert source["discovery"]["namespace"] == "odd.un_wpp.x2024"
    assert "'read_csv_auto' AS reader" in source["discovery"]["discover_sql"]
    assert f"'{CSV_URL}' AS path" in source["discovery"]["discover_sql"]

    assert table["id"] == "total_population_by_sex"
    assert table["ref"] == TABLE_REF
    assert "variant (default Medium)" in table["ask_for"]
    assert any("in thousands" in warning for warning in table["warnings"])
    assert any("ISO3_code IS NOT NULL" in warning for warning in table["warnings"])
    assert any("after 2023 are projections" in warning for warning in table["warnings"])
    assert table["columns_hint"]["PopTotal"].startswith("Total population on 1 July, in thousands")

    assert validation["id"] == TABLE_REF
    assert validation["release"] == "x2024"
    assert validation["source_release"] == "2024"
    assert validation["compare"] == "exact"
    assert validation["order_by"] == ["Time"]
    assert validation["limit"] == 5
    assert "read_csv_auto(" in validation["direct_sql"]
    assert f"'{CSV_URL}'" in validation["direct_sql"]
    assert "compression = 'gzip'" in validation["direct_sql"]
    assert "odd." not in validation["direct_sql"]
    assert f"FROM {TABLE_REF}" in validation["odd_sql"]
    for sql in (validation["direct_sql"], validation["odd_sql"]):
        assert ", ".join(SELECTED_COLUMNS) in sql
        assert "WHERE ISO3_code = 'DEU' AND Variant = 'Medium'" in sql
        assert "ORDER BY Time" in sql
        assert "LIMIT 5" in sql


def test_undesa_wpp_reader_options_are_valid_json() -> None:
    source = _source()
    discover_sql = source["discovery"]["discover_sql"]
    start = discover_sql.index("'{") + 1
    end = discover_sql.index("}'", start) + 1
    options = json.loads(discover_sql[start:end])
    assert options == {"compression": "gzip"}


def test_undesa_wpp_columns_hint_cover_selected_columns() -> None:
    source = _source()
    columns_hint = source["tables"][0]["columns_hint"]
    for column in SELECTED_COLUMNS:
        assert column in columns_hint
    # The published file exposes exactly these 18 columns.
    assert len(columns_hint) == 18
