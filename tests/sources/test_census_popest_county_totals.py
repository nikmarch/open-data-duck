from __future__ import annotations

import json
from pathlib import Path

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "census.popest-county-totals"
TABLE_REF = "odd.census_popest.v2025.county_totals"
FILE_URL = "https://www2.census.gov/programs-surveys/popest/datasets/2020-2025/counties/totals/co-est2025-alldata.csv"
SELECTED_COLUMNS = [
    "STATE",
    "COUNTY",
    "STNAME",
    "CTYNAME",
    "ESTIMATESBASE2020",
    "POPESTIMATE2024",
    "POPESTIMATE2025",
    "NPOPCHG2025",
    "BIRTHS2025",
    "DEATHS2025",
    "NETMIG2025",
]


def _load_source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def test_census_popest_county_totals_declares_latin1_csv_facade() -> None:
    source = _load_source()
    table = source["tables"][0]
    validation = table["validations"][0]
    metadata = "\n".join(
        [
            source["name"],
            source["authority"],
            source["attribution"],
            table["description"],
            "\n".join(table.get("ask_for", [])),
            "\n".join(table.get("warnings", [])),
            "\n".join(table.get("columns_hint", {}).values()),
            validation["direct_sql"],
            validation["odd_sql"],
            source["discovery"]["discover_sql"],
        ]
    ).casefold()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["license_url"] == "https://www.census.gov/data/developers/about/terms-of-service.html"
    assert "not census counts" in source["attribution"]
    assert source["release"]["latest"]["url"] == FILE_URL
    assert source["discovery"]["namespace"] == "odd.census_popest.v2025"
    assert "'read_csv' AS reader" in source["discovery"]["discover_sql"]
    assert f"'{FILE_URL}' AS path" in source["discovery"]["discover_sql"]
    assert len(source["tables"]) == 1
    assert table["id"] == "county_totals"
    assert table["ref"] == TABLE_REF
    assert any("SUMLEV" in item for item in table["ask_for"])
    assert any("latin-1" in warning for warning in table["warnings"])
    assert any("double counts" in warning for warning in table["warnings"])
    assert any("Connecticut" in warning for warning in table["warnings"])
    assert any("3,195 rows" in warning for warning in table["warnings"])
    assert validation["id"] == table["ref"]
    assert validation["release"] == "v2025"
    assert validation["source_release"] == "2025"
    assert validation["compare"] == "exact"
    assert validation["order_by"] == ["POPESTIMATE2025 DESC", "COUNTY"]
    assert validation["limit"] == 5
    assert "read_csv(" in validation["direct_sql"]
    assert f"'{FILE_URL}'" in validation["direct_sql"]
    assert "encoding = 'latin-1'" in validation["direct_sql"]
    assert f"FROM {TABLE_REF}" in validation["odd_sql"]
    for sql in (validation["direct_sql"], validation["odd_sql"]):
        assert ", ".join(SELECTED_COLUMNS) in sql
        assert "WHERE SUMLEV = '050' AND STATE = '02'" in sql
        assert "ORDER BY POPESTIMATE2025 DESC, COUNTY" in sql
    for fragment in [
        "population estimates program",
        "components of change",
        "doña ana",
        "county geoid",
        "census.cartographic.county-boundaries",
    ]:
        assert fragment in metadata


def test_census_popest_county_totals_reader_options_pin_latin1_encoding() -> None:
    source = _load_source()
    discover_sql = source["discovery"]["discover_sql"]
    start = discover_sql.index("'{") + 1
    end = discover_sql.index("}'", start) + 1
    options = json.loads(discover_sql[start:end])
    assert options == {"header": True, "encoding": "latin-1"}


def test_census_popest_county_totals_columns_hint_cover_fips_and_selected_columns() -> None:
    source = _load_source()
    columns_hint = source["tables"][0]["columns_hint"]
    for column in ["SUMLEV", "STATE", "COUNTY", "STNAME", "CTYNAME", "ESTIMATESBASE2020"]:
        assert column in columns_hint
    assert "leading zeros" in columns_hint["STATE"]
    assert "leading zeros" in columns_hint["COUNTY"]
    for family in ["POPESTIMATE", "NPOPCHG", "BIRTHS", "DEATHS", "NETMIG"]:
        assert f"{family}2020" in columns_hint
        assert "through" in columns_hint[f"{family}2020"]
