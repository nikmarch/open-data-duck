from __future__ import annotations

from pathlib import Path

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
WIND_SOURCE_ID = "usgs.uswtdb.wind-turbines"
SOLAR_SOURCE_ID = "usgs.uspvdb.solar-pv-projects"
WIND_NAMESPACE = "odd.usgs_uswtdb.latest"
SOLAR_NAMESPACE = "odd.usgs_uspvdb.latest"
WIND_ZIP = "https://energy.usgs.gov/uswtdb/assets/data/uswtdbCSV.zip"
SOLAR_ZIP = "https://energy.usgs.gov/uspvdb/assets/data/uspvdbCSV.zip"
WIND_PATH = f"zip://{WIND_ZIP}/*.csv"
SOLAR_PATH = f"zip://{SOLAR_ZIP}/*.csv"
LICENSE_URL = "https://www.usgs.gov/information-policies-and-instructions/copyrights-and-credits"
ZIPFS_REQUIREMENT = {"duckdb_extensions": [{"name": "zipfs", "repository": "community"}]}
READER_OPTIONS = '{"header":true}'

WIND_COLUMNS = [
    "case_id", "faa_ors", "faa_asn", "usgs_pr_id", "eia_id", "t_state", "t_county", "t_fips",
    "p_name", "p_year", "p_tnum", "p_cap", "t_manu", "t_model", "t_cap", "t_hh", "t_rd", "t_rsa",
    "t_ttlh", "t_retrofit", "t_retro_yr", "t_offshore", "t_conf_atr", "t_conf_loc", "t_img_date",
    "t_img_src", "xlong", "ylat",
]
SOLAR_COLUMNS = [
    "case_id", "multi_poly", "eia_id", "p_state", "p_county", "ylat", "xlong", "p_area",
    "p_img_date", "p_dig_conf", "p_name", "p_year", "p_pwr_reg", "p_tech_pri", "p_tech_sec",
    "p_sys_type", "p_axis", "p_azimuth", "p_tilt", "p_battery", "p_cap_ac", "p_cap_dc", "p_type",
    "p_agrivolt", "p_comm", "p_zscore",
]


def _source(source_id: str) -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == source_id)


def _only_table(source: dict) -> dict:
    assert len(source["tables"]) == 1
    return source["tables"][0]


def test_uswtdb_is_a_dynamic_latest_zipfs_source_keyed_on_the_csv_member_name() -> None:
    source = _source(WIND_SOURCE_ID)

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["requirements"] == ZIPFS_REQUIREMENT
    assert source["license_url"] == LICENSE_URL
    assert "10.5066/F7TX3DN0" in source["attribution"]
    assert "public domain" in source["attribution"]
    assert source["release"]["latest"]["url"] == WIND_ZIP
    assert source["release"]["pinned"] == {"duckdb_setting": "usgs_uswtdb_release", "example": "v9_1"}
    resolve_sql = source["release"]["latest"]["resolve_sql"]
    assert f"FROM glob('{WIND_PATH}')" in resolve_sql
    assert "uswtdb_([Vv][0-9]+_[0-9]+)_[0-9]{8}\\.csv$" in resolve_sql
    assert resolve_sql.lstrip().upper().startswith("SELECT")
    assert resolve_sql.count(";") == 1
    assert source["discovery"]["namespace"] == WIND_NAMESPACE
    assert _only_table(source)["id"] == "wind_turbines"


def test_uspvdb_is_a_dynamic_latest_zipfs_source_keyed_on_the_csv_member_name() -> None:
    source = _source(SOLAR_SOURCE_ID)

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["requirements"] == ZIPFS_REQUIREMENT
    assert source["license_url"] == LICENSE_URL
    assert "10.5066/P9IA3TUS" in source["attribution"]
    assert "public domain" in source["attribution"]
    assert source["release"]["latest"]["url"] == SOLAR_ZIP
    assert source["release"]["pinned"] == {"duckdb_setting": "usgs_uspvdb_release", "example": "v4_0"}
    resolve_sql = source["release"]["latest"]["resolve_sql"]
    assert f"FROM glob('{SOLAR_PATH}')" in resolve_sql
    assert "uspvdb_([Vv][0-9]+_[0-9]+)_[0-9]{8}\\.csv$" in resolve_sql
    assert resolve_sql.lstrip().upper().startswith("SELECT")
    assert resolve_sql.count(";") == 1
    assert source["discovery"]["namespace"] == SOLAR_NAMESPACE
    assert _only_table(source)["id"] == "solar_pv_projects"


def test_uswtdb_wind_turbines_facade_matches_issue_validation_pair() -> None:
    table = _only_table(_source(WIND_SOURCE_ID))
    validation = table["validations"][0]

    assert table["ref"] == f"{WIND_NAMESPACE}.wind_turbines"
    assert validation["id"] == table["ref"]
    assert validation["release"] == "latest"
    assert validation["source_release"] == "v9_1"
    assert validation["compare"] == "exact"
    assert validation["order_by"] == ["case_id"]
    assert validation["limit"] == 20
    assert f"read_csv_auto('{WIND_PATH}', header = true)" in validation["direct_sql"]
    assert "LOAD zipfs;" in validation["direct_sql"]
    assert f"FROM {table['ref']}" in validation["odd_sql"]
    assert "zipfs" not in validation["odd_sql"]
    for sql_field in ("direct_sql", "odd_sql"):
        assert "SELECT case_id, p_name, p_year, t_manu, t_model, t_cap, t_hh, t_rd, t_county, t_state, xlong, ylat" in validation[sql_field]
        assert "WHERE t_state = 'AK' AND p_name = 'Fire Island Project'" in validation[sql_field]
        assert "ORDER BY case_id" in validation[sql_field]
        assert "LIMIT 20" in validation[sql_field]


def test_uspvdb_solar_pv_projects_facade_matches_issue_validation_pair() -> None:
    table = _only_table(_source(SOLAR_SOURCE_ID))
    validation = table["validations"][0]

    assert table["ref"] == f"{SOLAR_NAMESPACE}.solar_pv_projects"
    assert validation["id"] == table["ref"]
    assert validation["release"] == "latest"
    assert validation["source_release"] == "v4_0"
    assert validation["compare"] == "exact"
    assert validation["order_by"] == ["case_id"]
    assert validation["limit"] == 10
    assert f"read_csv_auto('{SOLAR_PATH}', header = true)" in validation["direct_sql"]
    assert "LOAD zipfs;" in validation["direct_sql"]
    assert f"FROM {table['ref']}" in validation["odd_sql"]
    assert "zipfs" not in validation["odd_sql"]
    for sql_field in ("direct_sql", "odd_sql"):
        assert "SELECT case_id, eia_id, p_name, p_year, p_cap_ac, p_cap_dc, p_type, p_axis, p_county, p_state, xlong, ylat" in validation[sql_field]
        assert "WHERE p_state = 'AK'" in validation[sql_field]
        assert "ORDER BY case_id" in validation[sql_field]
        assert "LIMIT 10" in validation[sql_field]


def test_usgs_energy_discovery_globs_the_single_csv_member_of_each_zip() -> None:
    for source_id, name, path in (
        (WIND_SOURCE_ID, "wind_turbines", WIND_PATH),
        (SOLAR_SOURCE_ID, "solar_pv_projects", SOLAR_PATH),
    ):
        discover_sql = _source(source_id)["discovery"]["discover_sql"]

        assert discover_sql.count("'read_csv_auto' AS reader") == 1
        assert f"'{READER_OPTIONS}' AS reader_options" in discover_sql
        assert f"'{path}' AS path" in discover_sql
        assert f"'{name}' AS name" in discover_sql
        assert "NULL AS layer" in discover_sql
        assert "{release}" not in discover_sql
        assert discover_sql.count(";") == 1


def test_usgs_energy_columns_hint_uses_published_lowercase_header_names() -> None:
    """The source-contract canary compares columns_hint keys against the live
    schema, so every hinted column must be a real USWTDB/USPVDB header token."""
    wind_hints = _only_table(_source(WIND_SOURCE_ID))["columns_hint"]
    assert list(wind_hints) == WIND_COLUMNS

    solar_hints = _only_table(_source(SOLAR_SOURCE_ID))["columns_hint"]
    assert list(solar_hints) == SOLAR_COLUMNS

    for hints in (wind_hints, solar_hints):
        assert all(column == column.lower() for column in hints)


def test_usgs_energy_warnings_cover_versioned_zip_units_and_smoke_samples() -> None:
    wind_table = _only_table(_source(WIND_SOURCE_ID))
    wind_warnings = "\n".join(wind_table["warnings"]).casefold()
    assert "zipfs" in wind_warnings
    assert "uswtdb_v9_1_20260928.csv" in wind_warnings
    assert "usgs_uswtdb_release" in wind_warnings
    assert "never sum(p_cap)" in wind_warnings
    assert "t_state = 'na'" in wind_warnings
    assert "77,839" in wind_warnings
    assert "fire island project" in wind_warnings

    solar_table = _only_table(_source(SOLAR_SOURCE_ID))
    solar_warnings = "\n".join(solar_table["warnings"]).casefold()
    assert "zipfs" in solar_warnings
    assert "uspvdb_v4_0_20260414.csv" in solar_warnings
    assert "usgs_uspvdb_release" in solar_warnings
    assert "1 mw dc" in solar_warnings
    assert "yyyymmdd" in solar_warnings
    assert "6,611" in solar_warnings
    assert "kotzebue hybrid" in solar_warnings
