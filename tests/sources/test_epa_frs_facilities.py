from __future__ import annotations

import json
import re
from pathlib import Path

import duckdb

from odd.registry import load_registry
from odd.source_coverage import classify_source, load_plan, source_categories


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "epa.frs.facilities"
NAMESPACE = "odd.epa_frs.latest"
ZIP_URL = "zip://https://ordsext.epa.gov/FLA/www3/state_files/state_combined_ri.zip/"
MEMBERS = {
    "facilities": f"{ZIP_URL}RI_FACILITY_FILE.CSV",
    "facility_programs": f"{ZIP_URL}RI_PROGRAM_FILE.CSV",
}
# Published headers of RI_FACILITY_FILE.CSV (34 columns) in file order.
FACILITY_COLUMNS = [
    "FRS_FACILITY_DETAIL_REPORT_URL", "REGISTRY_ID", "PRIMARY_NAME", "LOCATION_ADDRESS",
    "SUPPLEMENTAL_LOCATION", "CITY_NAME", "COUNTY_NAME", "FIPS_CODE", "STATE_CODE", "STATE_NAME",
    "COUNTRY_NAME", "POSTAL_CODE", "FEDERAL_FACILITY_CODE", "FEDERAL_AGENCY_NAME", "TRIBAL_LAND_CODE",
    "TRIBAL_LAND_NAME", "CONGRESSIONAL_DIST_NUM", "CENSUS_BLOCK_CODE", "HUC_CODE", "EPA_REGION_CODE",
    "SITE_TYPE_NAME", "LOCATION_DESCRIPTION", "CREATE_DATE", "UPDATE_DATE", "US_MEXICO_BORDER_IND",
    "PGM_SYS_ACRNMS", "LATITUDE83", "LONGITUDE83", "CONVEYOR", "COLLECT_DESC", "ACCURACY_VALUE",
    "REF_POINT_DESC", "HDATUM_DESC", "SOURCE_DESC",
]
# Published headers of RI_PROGRAM_FILE.CSV (55 columns) in file order.
PROGRAM_COLUMNS = [
    "PGM_SYS_ACRNM", "PGM_SYS_ID", "REGISTRY_ID", "PRIMARY_NAME", "LOCATION_ADDRESS",
    "SUPPLEMENTAL_LOCATION", "CITY_NAME", "COUNTY_NAME", "FIPS_CODE", "STATE_CODE", "STATE_NAME",
    "COUNTRY_NAME", "POSTAL_CODE", "FEDERAL_FACILITY_CODE", "FEDERAL_AGENCY_CODE", "TRIBAL_LAND_CODE",
    "TRIBAL_LAND_NAME", "LEGISLATIVE_DIST_NUM", "HUC_CODE_8", "HUC_CODE_12", "EPA_REGION_CODE",
    "SITE_TYPE_NAME", "DATA_QUALITY_CODE", "LAST_REPORTED_DATE", "STD_NAME", "STD_LOC_ADDRESS",
    "STD_HOUSE_NUMBER", "STD_STREET_NAME", "STD_BASE_NAME", "STD_PREFIX", "STD_SUFFIX",
    "STD_STYPE_BEFORE", "STD_STYPE_AFTER", "STD_POSTAL_CODE", "STD_CITY_NAME", "STD_COUNTY_NAME",
    "STD_STATE_CODE", "STD_COUNTY_FIPS", "STD_COUNTRY", "STD_FULL_ADDRESS", "ADDR_TYPE", "LINK_MTHD",
    "LOCATION_DESCRIPTION", "CREATE_DATE", "UPDATE_DATE", "USER_ID", "SENSITIVE_IND", "USER_COMMENT",
    "PUBLIC_IND", "REFRESH_DATE", "SMALL_BUS_IND", "ENV_JUSTICE_CODE", "PARENT_PGM_SYS_ID",
    "STAND_ALONE_FLAG", "SOURCE_OF_DATA",
]
COLUMNS = {"facilities": FACILITY_COLUMNS, "facility_programs": PROGRAM_COLUMNS}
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


def test_epa_frs_is_a_public_domain_zipfs_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["requirements"] == {
        "duckdb_extensions": ["httpfs", {"name": "zipfs", "repository": "community"}]
    }
    assert source["license_url"] == "https://edg.epa.gov/EPA_Data_License.html"
    assert "Facility Registry Service" in source["authority"]
    assert "17 U.S.C. 105" in source["attribution"]
    assert source["release"]["latest"]["url"].startswith("https://www.epa.gov/frs/")
    assert "resolve_sql" not in source["release"]["latest"]
    assert source["discovery"]["namespace"] == NAMESPACE
    assert list(_tables()) == list(MEMBERS)
    for key in ("description", "homepage", "tags", "topics", "coverage", "cadence", "ai", "duckdb"):
        assert key not in source, key


def test_epa_frs_discovery_is_safe_and_never_exposes_the_contact_file() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]
    tokens = set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower()))
    assert not tokens & BLOCKED_TOKENS
    assert ";" not in discover_sql.rstrip().rstrip(";")
    assert "CONTACT_FILE" not in discover_sql
    assert "national_combined" not in discover_sql

    rows = duckdb.connect().execute(discover_sql).fetchall()
    assert [(row[0], row[1], row[2], row[3]) for row in rows] == [
        (name, "read_csv", path, None) for name, path in MEMBERS.items()
    ]
    assert [json.loads(row[4]) for row in rows] == [{"header": True, "all_varchar": True}] * 2


def test_epa_frs_tables_have_matching_whole_file_validation_pairs() -> None:
    assert _source()["discovery"]["force_download"] is True
    for table_id, table in _tables().items():
        ref = f"{NAMESPACE}.{table_id}"
        assert table["ref"] == ref
        assert table["rows_basis"] == "full"
        assert set(table["columns_hint"]) <= set(COLUMNS[table_id])
        assert "REGISTRY_ID" in table["columns_hint"]

        (validation,) = table["validations"]
        assert validation["id"] == ref
        assert validation["release"] == "latest"
        assert validation["source_release_floats"] is True
        assert validation["compare"] == "exact"

        direct_sql = validation["direct_sql"]
        odd_sql = validation["odd_sql"]
        assert "INSTALL zipfs FROM community; LOAD zipfs;" in direct_sql
        assert f"read_csv('{MEMBERS[table_id]}', header = true, all_varchar = true)" in direct_sql
        assert odd_sql.startswith("LOAD open_data_duck;\nATTACH ':memory:' AS odd (TYPE open_data_duck);\n")
        assert "zipfs" not in odd_sql
        assert f"FROM {ref}\n" in odd_sql
        # ordsext.epa.gov flips ETags between origins; the direct control sets force_download,
        # the facade gets it from discovery.force_download (#1434).
        assert "SET force_download = true;" in direct_sql
        assert "force_download" not in odd_sql

        def tail(sql: str) -> str:
            select = sql.index("SELECT")
            return sql[select : sql.index("\nFROM", select)] + sql[sql.index("WHERE") :]

        assert tail(direct_sql) == tail(odd_sql)
        assert "110000312082" in odd_sql


def test_epa_frs_warnings_cover_state_scope_etag_and_privacy() -> None:
    for table in _tables().values():
        warnings = "\n".join(table["warnings"])
        assert "Rhode Island only" in warnings
        assert "force_download" not in warnings
        assert "all_varchar" in warnings
        assert "monthly" in warnings
        for key in ("ask_for", "warnings"):
            assert all(isinstance(item, str) and len(item) > 10 for item in table[key]), (table["id"], key)
        assert all(isinstance(value, str) for value in table["columns_hint"].values())
    assert "national_combined.zip" in "\n".join(_tables()["facilities"]["warnings"])
    assert "CONTACT_FILE" in "\n".join(_tables()["facility_programs"]["warnings"])


def test_epa_frs_is_classified_as_us_environment() -> None:
    plan = load_plan(Path("docs/source-coverage.yml"))
    assert classify_source(SOURCE_ID, source_categories(SOURCE_ID), plan.classify) == ("environment", "us-national")
