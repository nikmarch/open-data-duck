from __future__ import annotations

import re
from pathlib import Path

import duckdb

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "epa.ghgrp"
NAMESPACE = "odd.epa_ghgrp.latest"
TABLE_IDS = ["facility_emissions", "facilities", "gases", "sectors", "subsectors"]
EFSERVICE = "https://data.epa.gov/efservice/"
BLOCKED_SOURCE_SQL_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
    "getvariable", "current_setting", "duckdb_settings", "duckdb_secrets",
}


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _discovered(release: str = "2023") -> dict[str, tuple]:
    """Run discover_sql offline (it touches no network) and key rows by table name."""
    with duckdb.connect() as connection:
        rows = connection.execute(_source()["discovery"]["discover_sql"].replace("{release}", release)).fetchall()
    return {row[0]: row for row in rows}


def test_epa_ghgrp_declares_five_table_facades_with_validations() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["license_url"] == "https://edg.epa.gov/EPA_Data_License.html"
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["release"]["pinned"] == {"duckdb_setting": "epa_ghgrp_year", "example": "2023"}
    assert source["discovery"]["namespace"] == NAMESPACE
    assert [table["id"] for table in source["tables"]] == TABLE_IDS

    for table in source["tables"]:
        ref = f"{NAMESPACE}.{table['id']}"
        assert table["ref"] == ref
        [validation] = table["validations"]
        assert validation["id"] == ref
        assert validation["source_release"] == "2023"
        assert validation["compare"] == "exact"
        assert f"FROM {ref}" in validation["odd_sql"]
        assert f"read_csv('{EFSERVICE}ghg." in validation["direct_sql"]
        assert f"LIMIT {validation['limit']};" in validation["direct_sql"]
        assert f"LIMIT {validation['limit']};" in validation["odd_sql"]


def test_epa_ghgrp_validation_pairs_set_force_download_on_both_sides() -> None:
    """Envirofacts answers DuckDB's HEAD probe with HTTP 500, so both sides of
    every pair must opt into a full GET download and the warnings must say so."""
    for table in _source()["tables"]:
        validation = table["validations"][0]
        assert "INSTALL httpfs;" in validation["direct_sql"]
        assert "SET force_download = true;" in validation["direct_sql"]
        assert "SET force_download = true;" in validation["odd_sql"]
        warnings = "\n".join(table["warnings"])
        assert "SET force_download = true;" in warnings
        assert "HTTP 500" in warnings or "HEAD with 500" in warnings


def test_epa_ghgrp_discovery_bakes_reporting_year_into_yearly_tables_only() -> None:
    discovered = _discovered("2019")

    assert sorted(discovered) == sorted(TABLE_IDS)
    for name, reader, path, layer, reader_options in discovered.values():
        assert reader == "sql"
        assert layer is None
        assert reader_options is None
        assert path.lstrip().startswith("SELECT ")
        assert "all_varchar = true" in path
    assert f"{EFSERVICE}ghg.pub_facts_sector_ghg_emission/year/equals/2019/CSV" in discovered["facility_emissions"][2]
    assert f"{EFSERVICE}ghg.pub_dim_facility/year/equals/2019/CSV" in discovered["facilities"][2]
    assert f"{EFSERVICE}ghg.pub_dim_ghg/CSV" in discovered["gases"][2]
    assert f"{EFSERVICE}ghg.pub_dim_sector/CSV" in discovered["sectors"][2]
    assert f"{EFSERVICE}ghg.pub_dim_subsector/CSV" in discovered["subsectors"][2]


def test_epa_ghgrp_discovered_sql_parses() -> None:
    with duckdb.connect() as connection:
        for name, _, path, _, _ in _discovered().values():
            connection.extract_statements(path)
            assert ";" not in path, name


def test_epa_ghgrp_source_controlled_sql_avoids_native_blocked_tokens() -> None:
    """The native validator tokenizes source SQL on non-alphanumerics and rejects
    blocked tokens even inside string literals."""
    source = _source()
    for sql in [source["discovery"]["discover_sql"], source["release"]["latest"]["resolve_sql"]]:
        tokens = set(re.findall(r"[A-Za-z0-9_]+", sql.lower()))
        assert not tokens & BLOCKED_SOURCE_SQL_TOKENS
        assert ";" not in sql.strip().rstrip(";")


def test_epa_ghgrp_latest_release_is_registry_recorded_year() -> None:
    source = _source()
    latest = source["release"]["latest"]
    assert latest["url"] == f"{EFSERVICE}ghg.pub_facts_sector_ghg_emission/year/equals/2023/CSV"
    with duckdb.connect() as connection:
        assert connection.execute(latest["resolve_sql"]).fetchone() == ("2023",)


def test_epa_ghgrp_columns_hint_matches_facade_select_list() -> None:
    """The source-contract canary compares columns_hint keys against the live
    schema, so every hinted column must be a column the facade SQL emits."""
    discovered = _discovered()
    for table in _source()["tables"]:
        path = discovered[table["id"]][2]
        for column in table["columns_hint"]:
            assert re.search(rf"\b{column}\b", path), (table["id"], column)

    warnings = "\n".join(
        warning for table in _source()["tables"] for warning in table["warnings"]
    ).casefold()
    assert "set variable epa_ghgrp_year" in warnings
    assert "supplier" in warnings
    assert "self-reported" in warnings
    assert "(facility_id, year)" in warnings
