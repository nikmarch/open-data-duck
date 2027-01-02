from __future__ import annotations

import re
from pathlib import Path

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "destatis.protection-seekers"
NAMESPACE = "odd.destatis_protection_seekers.latest"
API_BASE = "https://genesis.destatis.de/genesis/api/rest"
TABLES = {
    "protection_seekers_by_land": {
        "url": f"{API_BASE}/tables/12531-0021/data",
        "columns": ["land", "land_name", "reference_date", "sex", "country_group", "persons", "status"],
        "dimensions": "['statistic', 'content', 'GES', 'DLAND', 'STAG', 'LDRGR1']",
        "order_by": ["land", "reference_date"],
        "limit": 6,
    },
    "protection_seekers_by_status": {
        "url": f"{API_BASE}/tables/12531-0026/data",
        "columns": ["land", "land_name", "reference_date", "protection_status", "sex", "country_group", "persons", "status"],
        "dimensions": "['statistic', 'content', 'GES', 'SCHST2', 'DLAND', 'STAG', 'LDRGR1']",
        "order_by": ["protection_status", "sex"],
        "limit": 6,
    },
    "protection_seekers_by_permit": {
        "url": f"{API_BASE}/tables/12531-0007/data",
        "columns": ["reference_date", "permit", "sex", "persons", "status"],
        "dimensions": "['statistic', 'DINSG', 'content', 'GES', 'STAG', 'SCHST1']",
        "order_by": ["reference_date", "permit"],
        "limit": 6,
    },
    "benefit_recipients_by_status": {
        "url": f"{API_BASE}/tables/22221-0033/data",
        "columns": ["reference_date", "residence_status", "sex", "recipients", "status"],
        "dimensions": "['statistic', 'DINSG', 'content', 'GES', 'STAG', 'AUFST2']",
        "order_by": ["reference_date"],
        "limit": 6,
    },
    "benefit_recipients_by_housing": {
        "url": f"{API_BASE}/tables/22221-0035/data",
        "columns": ["reference_date", "housing", "age_group", "recipients", "status"],
        "dimensions": "['statistic', 'DINSG', 'content', 'UBGAT1', 'STAG', 'ALT071']",
        "order_by": ["reference_date", "housing"],
        "limit": 6,
    },
    "country_groups": {
        "url": f"{API_BASE}/variables/LDRGR1/values",
        "columns": ["country_group", "country_group_name_en", "country_group_name_de"],
        "order_by": ["country_group"],
        "limit": 3,
    },
    "protection_statuses": {
        "url": f"{API_BASE}/variables/SCHST2/values",
        "columns": ["protection_status", "protection_status_name_en", "protection_status_name_de"],
        "order_by": ["protection_status"],
        "limit": 3,
    },
    "permits": {
        "url": f"{API_BASE}/variables/SCHST1/values",
        "columns": ["permit", "permit_name_en", "permit_name_de"],
        "order_by": ["permit"],
        "limit": 3,
    },
}
CUBES = (
    "protection_seekers_by_land",
    "protection_seekers_by_status",
    "protection_seekers_by_permit",
    "benefit_recipients_by_status",
    "benefit_recipients_by_housing",
)
LOOKUPS = ("country_groups", "protection_statuses", "permits")
BLOCKED_SOURCE_SQL_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
    "getvariable", "current_setting", "duckdb_settings", "duckdb_secrets",
}


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _tables() -> dict[str, dict]:
    return {table["id"]: table for table in _source()["tables"]}


def _discover_blocks() -> dict[str, str]:
    blocks = {}
    for block in _source()["discovery"]["discover_sql"].split("UNION ALL"):
        name = re.search(r"SELECT '([a-z_]+)' AS name", block)
        assert name, block
        assert "'sql' AS reader" in block
        blocks[name.group(1)] = block
    return blocks


def test_destatis_protection_seekers_is_a_keyless_dl_de_by_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["categories"] == ["conflict-humanitarian"]
    assert source["geography"] == [{"level": "country", "code": "DE"}]
    assert source["license_url"] == "https://www.govdata.de/dl-de/by-2-0"
    assert "Destatis" in source["authority"]
    assert "12531-0021 / 12531-0026 / 12531-0007 / 22221-0033 / 22221-0035" in source["attribution"]
    assert "Datenlizenz Deutschland" in source["attribution"]
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert "auth" not in source
    assert source["release"]["latest"]["url"] == TABLES["protection_seekers_by_land"]["url"]
    assert source["discovery"]["namespace"] == NAMESPACE
    assert list(_tables()) == list(TABLES)


def test_destatis_protection_seekers_uses_only_the_keyless_genesis_rest_path() -> None:
    source_text = Path("registry/sources/destatis.protection-seekers.yml").read_text()
    assert "genesisWS" not in source_text.replace("/genesisWS/rest/2020 need a user token", "")
    for url in re.findall(r"https://genesis\.destatis\.de[^'\s]*", source_text):
        assert url.startswith(API_BASE), url


def test_destatis_protection_seekers_discover_sql_flattens_json_stat_cubes() -> None:
    blocks = _discover_blocks()
    assert list(blocks) == list(TABLES)
    for table_id in CUBES:
        block = blocks[table_id]
        expected = TABLES[table_id]
        assert f"read_json(''{expected['url']}''" in block
        assert "value DOUBLE[], status VARCHAR[], dimension JSON" in block
        # The cube layout is asserted so a Destatis reshuffle fails loudly instead of mislabeling rows.
        assert f"d.id = {expected['dimensions'].replace(chr(39), chr(39) * 2)}" in block
        assert "unexpected JSON-stat dimension order" in block
        # category.index is not in display order: codes are sorted by their index position.
        assert "list_sort" in block
        # Unknown or secret cells must become NULL, not 0.
        assert "IN (''.'', ''...'', ''x'', ''/'') THEN NULL" in block
        # The 31 December reference date is typed, not left as the GENESIS STAG string.
        assert "CAST(reference_date_code AS DATE) AS reference_date" in block
        for column in expected["columns"]:
            assert re.search(rf"\b{column}\b", block), (table_id, column)
    for table_id in LOOKUPS:
        assert f"read_json(''{TABLES[table_id]['url']}''" in blocks[table_id]
        assert "STRUCT(de VARCHAR, en VARCHAR)" in blocks[table_id]


def test_destatis_protection_seekers_land_cubes_keep_codes_and_names() -> None:
    blocks = _discover_blocks()
    for table_id in ("protection_seekers_by_land", "protection_seekers_by_status"):
        block = blocks[table_id]
        assert "WHEN ''05'' THEN ''Nordrhein-Westfalen''" in block
        assert "WHEN ''16'' THEN ''Thüringen''" in block
        assert "AS land_name" in block
    for table_id in ("protection_seekers_by_permit", "benefit_recipients_by_status", "benefit_recipients_by_housing"):
        assert "land_name" not in blocks[table_id]


def test_destatis_protection_seekers_discover_sql_passes_native_source_sql_guard() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]
    assert ";" not in discover_sql
    tokens = set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower()))
    assert not tokens & BLOCKED_SOURCE_SQL_TOKENS
    assert discover_sql.count("AS path") == len(TABLES)


def test_destatis_protection_seekers_tables_have_matching_validation_pairs() -> None:
    for table_id, table in _tables().items():
        expected = TABLES[table_id]
        assert table["ref"] == f"{NAMESPACE}.{table_id}"
        assert table["rows_basis"] == "full"
        assert table["rows_as_of"] == "2027-01-02"
        assert list(table["columns_hint"]) == expected["columns"]
        assert table["ask_for"]
        assert any("Smoke sample on 2027-01-02" in warning for warning in table["warnings"])

        (validation,) = table["validations"]
        assert validation["id"] == table["ref"]
        assert validation["release"] == "latest"
        assert validation["source_release_floats"] is True
        assert validation["compare"] == "exact"
        assert validation["order_by"] == expected["order_by"]
        assert validation["limit"] == expected["limit"]
        assert f"'{expected['url']}'" in validation["direct_sql"]
        assert validation["direct_sql"].startswith("LOAD httpfs;")
        assert f"FROM {table['ref']}" in validation["odd_sql"]
        assert "read_json" not in validation["odd_sql"]
        assert f"ORDER BY {', '.join(expected['order_by'])}" in validation["odd_sql"]
        for sql in (validation["direct_sql"], validation["odd_sql"]):
            assert sql.rstrip().endswith(f"LIMIT {expected['limit']};")


def test_destatis_protection_seekers_row_estimates_match_cube_sizes() -> None:
    tables = _tables()
    # GENESIS cube sizes on 2027-01-02: product of the dimension sizes.
    assert tables["protection_seekers_by_land"]["rows_estimate"] == 3 * 16 * 19 * 41
    assert tables["protection_seekers_by_status"]["rows_estimate"] == 2 * 10 * 16 * 19 * 40
    assert tables["protection_seekers_by_permit"]["rows_estimate"] == 3 * 19 * 43
    assert tables["benefit_recipients_by_status"]["rows_estimate"] == 3 * 6 * 10
    assert tables["benefit_recipients_by_housing"]["rows_estimate"] == 4 * 6 * 6
    assert tables["country_groups"]["rows_estimate"] == 40
    assert tables["protection_statuses"]["rows_estimate"] == 10
    assert tables["permits"]["rows_estimate"] == 43


def test_destatis_protection_seekers_direct_controls_do_not_reuse_the_facade_flatten() -> None:
    tables = _tables()
    for table_id in CUBES:
        direct = tables[table_id]["validations"][0]["direct_sql"]
        assert "list_sort" not in direct
        assert "category.index" in direct
        assert "d.value[" in direct
    land = tables["protection_seekers_by_land"]["validations"][0]
    assert "d.value[((p_ges * d.size[4] + p_land) * d.size[5] + p_stag) * d.size[6] + p_group + 1]" in land["direct_sql"]
    assert "sex = '%TOTAL%' AND country_group = '%TOTAL%'" in land["odd_sql"]
    status = tables["protection_seekers_by_status"]["validations"][0]
    assert "(SELECT unnest(['GESM', 'GESW']) AS code) g" in status["direct_sql"]
    assert "country_group = 'ASIEN'" in status["odd_sql"]
    assert "%TOTAL%" not in status["odd_sql"]


def test_destatis_protection_seekers_warns_about_totals_overlaps_ukraine_and_throttling() -> None:
    tables = _tables()
    for table_id in CUBES:
        warnings = "\n".join(tables[table_id]["warnings"])
        assert "'%TOTAL%'" in warnings
        assert "zu viele Anfragen" in warnings
        assert "category.index" in warnings
        assert "Datenlizenz Deutschland" in warnings
    for table_id in ("protection_seekers_by_land", "protection_seekers_by_status", "protection_seekers_by_permit"):
        warnings = "\n".join(tables[table_id]["warnings"])
        assert "31 December" in warnings
        assert "not new arrivals" in warnings
        assert "Ukrainians with temporary protection" in warnings
        assert "multiple of 5" in warnings
        assert "eurostat.migr.asylum" in warnings
    land = "\n".join(tables["protection_seekers_by_land"]["warnings"])
    assert "Never sum across country groups" in land
    assert "3,176,950 of 3,236,390" in land
    status = "\n".join(tables["protection_seekers_by_status"]["warnings"])
    assert "no '%TOTAL%' member for sex or country_group" in status
    assert "Do not sum across levels" in status
    assert "'SCHUTZST-AK-4'" in status
    permit = "\n".join(tables["protection_seekers_by_permit"]["warnings"])
    assert "no '%TOTAL%' member for permit" in permit
    assert "'RECF-24' temporary protection is 0 before 2022" in permit
    for table_id in ("benefit_recipients_by_status", "benefit_recipients_by_housing"):
        warnings = "\n".join(tables[table_id]["warnings"])
        assert "22221-0002" in warnings
        assert "do not join them" in warnings
        assert "Bürgergeld" in warnings
        assert "Regelleistungen" in warnings
    assert "leading zero" in tables["protection_seekers_by_land"]["columns_hint"]["land"]
    assert "leading zero" in tables["protection_seekers_by_status"]["columns_hint"]["land"]
