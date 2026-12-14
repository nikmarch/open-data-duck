from __future__ import annotations

from pathlib import Path

import pytest

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "arcgis.fema.nri"
NAMESPACE = "odd.arcgis_fema_nri.latest"
BASE_URL = "https://services.arcgis.com/XG15cJAlne2vxtgt/ArcGIS/rest/services"
COUNTIES_URL = f"{BASE_URL}/National_Risk_Index_Counties/FeatureServer/0"
TRACTS_URL = f"{BASE_URL}/National_Risk_Index_Census_Tracts/FeatureServer/0"
COUNTY_COLUMNS = [
    "county_fips",
    "state",
    "county",
    "population",
    "risk_score",
    "risk_rating",
    "eal_total_usd",
    "sovi_score",
    "resl_score",
    "nri_version",
]
TABLES = {
    "nri_counties": {
        "query": (
            f"{COUNTIES_URL}/query?f=json&where=STATEABBRV%3D%27AK%27"
            "&outFields=STCOFIPS%2CSTATEABBRV%2CCOUNTY%2CPOPULATION%2CRISK_SCORE%2CRISK_RATNG"
            "%2CEAL_VALT%2CSOVI_SCORE%2CRESL_SCORE%2CNRI_VER"
            "&returnGeometry=false&orderByFields=STCOFIPS&resultRecordCount=50"
        ),
        "order_by": "county_fips",
        "columns": COUNTY_COLUMNS,
    },
    "nri_census_tracts": {
        "query": (
            f"{TRACTS_URL}/query?f=json&where=STATEABBRV%3D%27AK%27"
            "&outFields=TRACTFIPS%2CSTCOFIPS%2CSTATEABBRV%2CCOUNTY%2CPOPULATION%2CRISK_SCORE%2CRISK_RATNG"
            "%2CEAL_VALT%2CSOVI_SCORE%2CRESL_SCORE%2CNRI_VER"
            "&returnGeometry=false&orderByFields=TRACTFIPS&resultRecordCount=200"
        ),
        "order_by": "tract_fips",
        "columns": ["tract_fips", *COUNTY_COLUMNS],
    },
}


def _load_source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _table(source: dict, table_id: str) -> dict:
    return next(table for table in source["tables"] if table["id"] == table_id)


def test_fema_nri_source_metadata() -> None:
    source = _load_source()
    assert source["status"] == "candidate"
    assert source["source_type"] == "arcgis"
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert "39485e8035d446a5bff03259508ae355" in source["license_url"]
    assert "not endorsed by FEMA" in source["attribution"]
    assert "NRI_VER" in source["attribution"]
    assert source["release"]["latest"] == {"method": "static-arcgis-rest-query", "url": COUNTIES_URL}
    assert source["discovery"]["namespace"] == NAMESPACE
    assert [table["id"] for table in source["tables"]] == list(TABLES)


@pytest.mark.parametrize("table_id", list(TABLES))
def test_fema_nri_table_declares_bounded_arcgis_rest_facade(table_id: str) -> None:
    spec = TABLES[table_id]
    table = _table(_load_source(), table_id)
    validation = table["validations"][0]
    ref = f"{NAMESPACE}.{table_id}"
    metadata = "\n".join(
        [
            table["description"],
            "\n".join(table.get("ask_for", [])),
            "\n".join(table.get("warnings", [])),
        ]
    ).casefold()

    assert table["ref"] == ref
    assert list(table["columns_hint"]) == spec["columns"]
    assert validation["id"] == ref
    assert validation["compare"] == "exact"
    assert validation["order_by"] == [spec["order_by"]]
    assert validation["limit"] == 5
    assert f"read_json('{spec['query']}')" in validation["direct_sql"]
    assert "outFields=*" not in validation["direct_sql"]
    assert f"FROM {ref}" in validation["odd_sql"]
    assert "LOAD httpfs" not in validation["odd_sql"]
    for sql in (validation["direct_sql"], validation["odd_sql"]):
        assert ", ".join(spec["columns"]) in sql
        assert f"ORDER BY {spec['order_by']}" in sql
        assert "LIMIT 5" in sql
    for fragment in [
        "national risk index",
        "stateabbrv='ak'",
        "returngeometry=false",
        "maxrecordcount=2000",
        "outfields=*",
        "resultoffset",
        "not a local risk assessment",
    ]:
        assert fragment in metadata


def test_fema_nri_discovery_rows_are_escaped_sql_readers() -> None:
    discover_sql = _load_source()["discovery"]["discover_sql"]
    assert discover_sql.count("UNION ALL") == 1
    assert ";" not in discover_sql.rstrip().rstrip(";")
    for table_id, spec in TABLES.items():
        assert f"'{table_id}' AS name" in discover_sql
        assert f"read_json(''{spec['query']}'')" in discover_sql
        assert f"ORDER BY {spec['order_by']}' AS path" in discover_sql
        for column in spec["columns"]:
            assert f" AS {column}" in discover_sql
    assert discover_sql.count("'sql' AS reader") == 2
