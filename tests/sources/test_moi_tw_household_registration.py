from __future__ import annotations

import json
import re
from pathlib import Path

import duckdb

from odd.registry import load_registry

ROW_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "moi_tw.household-registration"
NAMESPACE = "odd.moi_tw.latest"
API_BASE = "https://www.ris.gov.tw/rs-opendata/api/v1/datastore"
POPULATION_YEARS = [str(year) for year in range(106, 115)]
POPULATION_URLS = [f"{API_BASE}/ODRP048/{year}" for year in POPULATION_YEARS]
FERTILITY_URLS = {"114": f"{API_BASE}/ODRP116/114", "113": f"{API_BASE}/ODRP116/113"}
BLOCKED_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
    "getvariable", "current_setting", "duckdb_settings", "duckdb_secrets",
}
POPULATION_COLUMNS = ["roc_year", "year", "site_id", "people_total", "area_km2", "population_density"]
FERTILITY_COLUMNS = [
    "roc_year", "year", "according", "area_code", "site_id", "total_fertility_rate", "general_fertility_rate",
    "asfr_15_19", "asfr_20_24", "asfr_25_29", "asfr_30_34", "asfr_35_39", "asfr_40_44", "asfr_45_49",
]


def _envelope(rows: list[dict]) -> str:
    """The ris.gov.tw datastore envelope: every value is a JSON string, including the counts."""
    return json.dumps(
        {
            "responseCode": "OD-0101-S",
            "responseMessage": "處理完成",
            "totalPage": "1",
            "totalDataSize": str(len(rows)),
            "page": "1",
            "pageDataSize": str(len(rows)),
            "responseData": rows,
        },
        ensure_ascii=False,
    )


# ODRP048 (population density) rows as served for year 114, including a
# placeholder-valued island group row.
POPULATION_114 = _envelope(
    [
        {"statistic_yyy": "114", "site_id": "新北市永和區", "people_total": "211536", "area": "5.7138", "population_density": "37021.94687"},
        {"statistic_yyy": "114", "site_id": "臺東縣達仁鄉", "people_total": "3437", "area": "306.4454", "population_density": "11.21570107"},
        {"statistic_yyy": "114", "site_id": "東沙群島", "people_total": "…", "area": "2.38", "population_density": "…"},
    ]
)
POPULATION_106 = _envelope(
    [
        {"statistic_yyy": "106", "site_id": "新北市永和區", "people_total": "222585", "area": "5.7138", "population_density": "38955.58"},
    ]
)
# ODRP116 (fertility) year 114 uses English field names ...
FERTILITY_114 = _envelope(
    [
        {
            "statistical_year": "114", "according": "按發生日期分", "area_code": "63000030", "site_id": "臺北市大安區",
            "total_fertility_rate": "775", "general_fertility_rate": "22",
            "agespecificfertilityrate_age15-19": "0", "agespecificfertilityrate_age20-24": "4",
            "agespecificfertilityrate_age25-29": "23", "agespecificfertilityrate_age30-34": "66",
            "agespecificfertilityrate_age35-39": "48", "agespecificfertilityrate_age40-44": "12",
            "agespecificfertilityrate_age45-49": "2",
        },
    ]
)
# ... while year 113 uses Chinese field names for the same columns.
FERTILITY_113 = _envelope(
    [
        {
            "統計年": "113", "按照別": "按發生日期分", "行政區域代碼": "63000030", "區域別": "臺北市大安區",
            "總生育率": "1015", "一般生育率": "28",
            "15至19歲生育率": "0", "20至24歲生育率": "6", "25至29歲生育率": "31", "30至34歲生育率": "85",
            "35至39歲生育率": "63", "40至44歲生育率": "16", "45至49歲生育率": "2",
        },
    ]
)


def _projected_columns(select_sql: str) -> list[str]:
    """Output column names of a flat SELECT list: the AS alias, or the bare column itself."""
    projection = select_sql.split("FROM (")[0]
    projection = projection.lstrip()[len("SELECT "):]
    return [re.split(r"\sAS\s+", item.strip())[-1].strip() for item in projection.split(",\n") if item.strip()]


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _tables() -> dict[str, dict]:
    return {table["id"]: table for table in _source()["tables"]}


def _discovery_rows() -> dict[str, tuple[str, str]]:
    discover_sql = _source()["discovery"]["discover_sql"]
    rows = duckdb.connect().execute(discover_sql.rstrip().rstrip(";")).fetchall()
    return {name: (reader, path) for name, reader, path in rows}


def test_moi_tw_household_registration_is_a_keyless_ogdl_json_api() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["authority"].startswith("Department of Household Registration, Ministry of the Interior")
    assert "ODRP048" in source["authority"] and "ODRP116" in source["authority"]
    assert source["license_url"] == "https://data.gov.tw/license"
    assert "Open Government Data License, version 1.0" in source["attribution"]
    assert "CC BY 4.0" in source["attribution"]
    assert source["release"]["latest"]["method"] == "static-ris-opendata-api-json"
    assert source["release"]["latest"]["url"] == POPULATION_URLS[-1]
    assert source["release"]["latest"]["source_release"] == "114"
    assert "resolve_sql" not in source["release"]["latest"]
    assert "auth" not in source
    assert source["discovery"]["namespace"] == NAMESPACE
    assert [table["id"] for table in source["tables"]] == ["township_population_density", "township_fertility_rates"]
    for legacy_field in ("duckdb", "description", "homepage", "ai", "tags", "topics", "coverage", "cadence"):
        assert legacy_field not in source


def test_moi_tw_household_registration_tables_have_matching_validation_pairs() -> None:
    tables = _tables()

    population = tables["township_population_density"]
    assert population["ref"] == f"{NAMESPACE}.township_population_density"
    assert population["rows_estimate"] > 0
    assert ROW_DATE.fullmatch(population["rows_as_of"])
    assert population["rows_basis"] == "full"
    assert list(population["columns_hint"]) == POPULATION_COLUMNS

    fertility = tables["township_fertility_rates"]
    assert fertility["ref"] == f"{NAMESPACE}.township_fertility_rates"
    assert fertility["rows_estimate"] > 0
    assert ROW_DATE.fullmatch(fertility["rows_as_of"])
    assert fertility["rows_basis"] == "full"
    assert list(fertility["columns_hint"]) == FERTILITY_COLUMNS

    for table in tables.values():
        [validation] = table["validations"]
        assert validation["id"] == table["ref"]
        assert validation["release"] == "latest"
        assert validation["source_release"] == "114"
        assert validation["compare"] == "exact"
        assert validation["limit"] == 10
        direct_sql = validation["direct_sql"]
        odd_sql = validation["odd_sql"]
        assert direct_sql.startswith("INSTALL httpfs; LOAD httpfs;\n")
        assert "unnest(responseData, recursive := true)" in direct_sql
        assert odd_sql.startswith("LOAD open_data_duck;\nATTACH ':memory:' AS odd (TYPE open_data_duck);\n")
        assert f"FROM {table['ref']}\n" in odd_sql
        assert "read_json" not in odd_sql
        assert "httpfs" not in odd_sql
        # The facade holds every served year; the pair pins ROC 114 on both sides.
        assert "WHERE year = 2025" in odd_sql
        assert "LIMIT 10;" in direct_sql and "LIMIT 10;" in odd_sql

    [population_validation] = population["validations"]
    assert f"'{POPULATION_URLS[-1]}'" in population_validation["direct_sql"]
    assert population_validation["order_by"] == ["site_id"]
    for sql in (population_validation["direct_sql"], population_validation["odd_sql"]):
        assert "site_id IN ('臺北市大安區', '新北市永和區', '臺東縣達仁鄉', '高雄市三民區')" in sql
        assert "ORDER BY site_id" in sql

    [fertility_validation] = fertility["validations"]
    assert f"'{FERTILITY_URLS['114']}'" in fertility_validation["direct_sql"]
    assert fertility_validation["order_by"] == ["area_code"]
    assert 'TRY_CAST("agespecificfertilityrate_age30-34" AS DOUBLE) AS asfr_30_34' in fertility_validation["direct_sql"]
    for sql in (fertility_validation["direct_sql"], fertility_validation["odd_sql"]):
        assert "area_code IN ('10004010', '63000030', '63000070', '65000010')" in sql
        assert "ORDER BY area_code" in sql


def test_moi_tw_household_registration_discovery_rows_are_single_safe_sql_facades() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]

    tokens = set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower()))
    assert not tokens & BLOCKED_TOKENS
    # Native ValidateSourceControlledSql rejects any literal ';' even inside
    # string literals, so discover_sql must be exactly one statement.
    assert discover_sql.count(";") == 1
    assert discover_sql.rstrip().endswith(";")

    rows = _discovery_rows()
    assert list(rows) == ["township_population_density", "township_fertility_rates"]
    for name, (reader, path) in rows.items():
        assert reader == "sql", name
        assert ";" not in path
        assert path.lstrip().upper().startswith("SELECT ")
        assert "unnest(responseData, recursive := true)" in path

    _, population_path = rows["township_population_density"]
    for url in POPULATION_URLS:
        assert f"'{url}'" in population_path
        assert f"''{url}''" in discover_sql
    # Years 100 to 105 answer OD-0102-S 查無資料 and must not be listed.
    assert f"'{API_BASE}/ODRP048/105'" not in population_path
    assert f"'{API_BASE}/ODRP048/115'" not in population_path
    assert _projected_columns(population_path) == POPULATION_COLUMNS

    _, fertility_path = rows["township_fertility_rates"]
    for url in FERTILITY_URLS.values():
        assert f"'{url}'" in fertility_path
    assert f"'{API_BASE}/ODRP116/112'" not in fertility_path
    english_branch, chinese_branch = fertility_path.split("UNION ALL")
    assert f"'{FERTILITY_URLS['114']}'" in english_branch
    assert f"'{FERTILITY_URLS['113']}'" in chinese_branch
    assert '"統計年"' in chinese_branch and '"總生育率"' in chinese_branch
    for branch in (english_branch, chinese_branch):
        assert _projected_columns(branch) == FERTILITY_COLUMNS


def test_moi_tw_household_registration_population_facade_casts_and_nulls_placeholders(tmp_path: Path) -> None:
    """The population SELECT, pointed at local envelope files, casts values and turns … into NULL."""
    local_files = {}
    for year in POPULATION_YEARS:
        sample = tmp_path / f"ODRP048_{year}.json"
        sample.write_text(POPULATION_114 if year == "114" else POPULATION_106, encoding="utf-8")
        local_files[year] = sample.as_posix()
    _, path = _discovery_rows()["township_population_density"]
    local_sql = path
    for year, url in zip(POPULATION_YEARS, POPULATION_URLS):
        local_sql = local_sql.replace(f"'{url}'", f"'{local_files[year]}'")

    con = duckdb.connect()
    described = con.execute(f"DESCRIBE {local_sql}").fetchall()
    assert [row[0] for row in described] == POPULATION_COLUMNS
    assert dict((row[0], row[1]) for row in described) == {
        "roc_year": "INTEGER", "year": "INTEGER", "site_id": "VARCHAR",
        "people_total": "BIGINT", "area_km2": "DOUBLE", "population_density": "DOUBLE",
    }

    rows = con.execute(f"SELECT * FROM ({local_sql}) WHERE roc_year = 114 ORDER BY site_id").fetchall()
    assert rows == [
        (114, 2025, "新北市永和區", 211536, 5.7138, 37021.94687),
        (114, 2025, "東沙群島", None, 2.38, None),
        (114, 2025, "臺東縣達仁鄉", 3437, 306.4454, 11.21570107),
    ]
    # Eight copies of the year-106 file stand in for years 106 to 113: every
    # URL is read and roc_year/year come from the payload, not the URL.
    assert con.execute(f"SELECT count(*), count(DISTINCT roc_year), sum(year - roc_year) / count(*) FROM ({local_sql})").fetchall() == [(11, 2, 1911.0)]


def test_moi_tw_household_registration_fertility_facade_unifies_english_and_chinese_pages(tmp_path: Path) -> None:
    """The fertility SELECT maps the English year-114 page and the Chinese year-113 page onto one column list."""
    english = tmp_path / "ODRP116_114.json"
    english.write_text(FERTILITY_114, encoding="utf-8")
    chinese = tmp_path / "ODRP116_113.json"
    chinese.write_text(FERTILITY_113, encoding="utf-8")
    _, path = _discovery_rows()["township_fertility_rates"]
    local_sql = path.replace(f"'{FERTILITY_URLS['114']}'", f"'{english.as_posix()}'").replace(
        f"'{FERTILITY_URLS['113']}'", f"'{chinese.as_posix()}'"
    )

    con = duckdb.connect()
    described = con.execute(f"DESCRIBE {local_sql}").fetchall()
    assert [row[0] for row in described] == FERTILITY_COLUMNS
    types = dict((row[0], row[1]) for row in described)
    assert types["roc_year"] == "INTEGER" and types["year"] == "INTEGER"
    assert types["area_code"] == "VARCHAR" and types["site_id"] == "VARCHAR"
    assert all(types[column] == "DOUBLE" for column in FERTILITY_COLUMNS[5:])

    rows = con.execute(f"SELECT * FROM ({local_sql}) ORDER BY roc_year").fetchall()
    assert rows == [
        (113, 2024, "按發生日期分", "63000030", "臺北市大安區", 1015.0, 28.0, 0.0, 6.0, 31.0, 85.0, 63.0, 16.0, 2.0),
        (114, 2025, "按發生日期分", "63000030", "臺北市大安區", 775.0, 22.0, 0.0, 4.0, 23.0, 66.0, 48.0, 12.0, 2.0),
    ]


def test_moi_tw_household_registration_hints_warn_about_per_mille_rates_and_roc_years() -> None:
    tables = _tables()

    population = tables["township_population_density"]
    assert "roc_year + 1911" in population["columns_hint"]["year"]
    assert "NULL" in population["columns_hint"]["people_total"]
    assert "東沙群島" in population["columns_hint"]["people_total"]
    warnings = "\n".join(population["warnings"]).casefold()
    assert "chinese only" in warnings and "no numeric area code" in warnings
    assert "join to township_fertility_rates on site_id" in warnings
    assert "placeholder" in warnings and "null" in warnings
    assert "106 to 114" in warnings and "查無資料" in warnings
    assert "registered" in warnings and "not a census count" in warnings
    assert "smoke sample" in warnings and "23,299,132" in warnings
    ask_for = "\n".join(population["ask_for"]).casefold()
    assert "year" in ask_for and "site_id" in ask_for

    fertility = tables["township_fertility_rates"]
    assert "per 1,000 women" in fertility["columns_hint"]["total_fertility_rate"]
    assert "63000030" in fertility["columns_hint"]["area_code"]
    assert "agespecificfertilityrate_age15-19" in fertility["columns_hint"]["asfr_15_19"]
    warnings = "\n".join(fertility["warnings"]).casefold()
    assert "per 1,000 women" in warnings and "divide total_fertility_rate by 1,000" in warnings
    assert "no county/city or national subtotal rows" in warnings
    assert "113 and 114" in warnings and "查無資料" in warnings
    assert "english field names" in warnings and "chinese field names" in warnings
    assert "hyphens" in warnings and "asfr_15_19" in warnings
    assert "smoke sample" in warnings and "368 rows" in warnings
    ask_for = "\n".join(fertility["ask_for"]).casefold()
    assert "area_code" in ask_for and "site_id" in ask_for


def test_moi_tw_household_registration_list_items_are_strings() -> None:
    for table in _tables().values():
        for key in ("ask_for", "warnings"):
            items = table[key]
            assert isinstance(items, list) and items
            assert all(isinstance(item, str) and item.strip() for item in items), key
