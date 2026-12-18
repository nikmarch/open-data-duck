from __future__ import annotations

import re
from pathlib import Path

import duckdb

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "census.foreign-trade"
NAMESPACE = "odd.census_foreign_trade.latest"
COUNTRY_URL = "https://www.census.gov/foreign-trade/balance/country.xlsx"
EXPORTS_URL = "https://www.census.gov/foreign-trade/statistics/product/enduse/exports/enduse_exports.xlsx"
IMPORTS_URL = "https://www.census.gov/foreign-trade/statistics/product/enduse/imports/enduse_imports.xlsx"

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


def _discovery_paths() -> dict[str, str]:
    discover_sql = _source()["discovery"]["discover_sql"]
    rows = duckdb.connect().execute(discover_sql.rstrip().rstrip(";")).fetchall()
    assert all(reader == "sql" for _, reader, _ in rows)
    return {name: path for name, _, path in rows}


def _tokens(sql: str) -> set[str]:
    # Native ValidateSourceControlledSql splits on every non-alphanumeric char.
    return set(re.findall(r"[A-Za-z0-9_]+", sql.lower()))


def test_census_foreign_trade_is_a_keyless_xlsx_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["authority"].startswith("U.S. Census Bureau")
    assert source["license_url"] == "https://www.census.gov/about/policies/copyright.html"
    assert "file date" in source["attribution"]
    assert source["requirements"] == {"duckdb_extensions": ["httpfs", "excel"]}
    assert source["discovery"]["namespace"] == NAMESPACE
    assert "auth" not in source
    for legacy_field in ("duckdb", "description", "homepage", "ai", "tags", "topics"):
        assert legacy_field not in source


def test_census_foreign_trade_discovery_sql_is_safe_and_parses() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]
    assert not _tokens(discover_sql) & BLOCKED_TOKENS
    assert discover_sql.count(";") == 1

    paths = _discovery_paths()
    assert set(paths) == {"country_monthly", "enduse_annual"}
    for path in paths.values():
        assert ";" not in path
        assert not _tokens(path) & BLOCKED_TOKENS
        # Nested facade SQL must parse as one statement (parse only, no network).
        assert len(duckdb.connect().extract_statements(path)) == 1

    assert f"read_xlsx('{COUNTRY_URL}', all_varchar = true)" in paths["country_monthly"]
    # Annual totals are not months, and trailing unreleased 0.0 months are cut.
    assert "EXCLUDE (year, CTY_CODE, CTYNAME, IYR, EYR)" in paths["country_monthly"]
    assert "WHERE value_usd_millions <> 0" in paths["country_monthly"]
    assert "year * 100 + month <= last_period" in paths["country_monthly"]

    assert f"read_xlsx('{EXPORTS_URL}', all_varchar = true)" in paths["enduse_annual"]
    assert f"read_xlsx('{IMPORTS_URL}', all_varchar = true)" in paths["enduse_annual"]
    # Year columns roll forward each release; never hard-code value_16..value_25.
    assert "COLUMNS('^value_')" in paths["enduse_annual"]
    assert "value_16" not in paths["enduse_annual"]


def test_census_foreign_trade_country_monthly_trims_unreleased_months() -> None:
    path = _discovery_paths()["country_monthly"]
    fixture = (
        "(SELECT * FROM (VALUES "
        "('2026', '5700', 'China', '10', '20', '0', '0', '0', '0', '0', '0', '0', '0', '0', '0', '30', "
        "'1', '0', '0', '0', '0', '0', '0', '0', '0', '0', '0', '0', '1'), "
        "('2025', '9999', 'Tiny', '0', '0', '0', '0', '0', '0', '0', '0', '0', '0', '0', '0', '0', "
        "'0', '0', '0', '0', '0', '0', '0', '0', '0', '0', '0', '5', '5')) "
        "AS t(year, CTY_CODE, CTYNAME, IJAN, IFEB, IMAR, IAPR, IMAY, IJUN, IJUL, IAUG, ISEP, IOCT, INOV, IDEC, IYR, "
        "EJAN, EFEB, EMAR, EAPR, EMAY, EJUN, EJUL, EAUG, ESEP, EOCT, ENOV, EDEC, EYR))"
    )
    sql = path.replace(f"read_xlsx('{COUNTRY_URL}', all_varchar = true)", fixture)
    rows = duckdb.connect().execute(sql).fetchall()

    periods = {(year, month) for year, month, *_ in rows}
    assert max(periods) == (2026, 2)
    assert (2026, 3) not in periods
    # Real zeros inside released months stay (Tiny has 0 in every 2025 month but December).
    assert (2025, 1, "9999", "Tiny", "exports", 0.0) in rows
    assert (2025, 12, "9999", "Tiny", "exports", 5.0) in rows
    assert len(rows) == 2 * 12 + 2 * 2


def test_census_foreign_trade_tables_have_matching_validation_pairs() -> None:
    tables = _tables()
    assert set(tables) == {"country_monthly", "enduse_annual"}

    expected_columns = {
        "country_monthly": ["year", "month", "cty_code", "cty_name", "flow", "value_usd_millions"],
        "enduse_annual": ["year", "flow", "cty_code", "cty_name", "end_use_code", "end_use_desc", "value_usd"],
    }
    for table_id, table in tables.items():
        assert table["ref"] == f"{NAMESPACE}.{table_id}"
        assert list(table["columns_hint"]) == expected_columns[table_id]
        (validation,) = table["validations"]
        assert validation["id"] == table["ref"]
        assert validation["release"] == "latest"
        assert validation["compare"] == "exact"
        assert "read_xlsx(" in validation["direct_sql"]
        assert "INSTALL excel;" in validation["direct_sql"]
        assert f"FROM {table['ref']}\n" in validation["odd_sql"]
        assert "read_xlsx" not in validation["odd_sql"]
        for sql in (validation["direct_sql"], validation["odd_sql"]):
            assert f"LIMIT {validation['limit']};" in sql
            assert "ORDER BY " + ", ".join(validation["order_by"]) in sql

    country = tables["country_monthly"]["validations"][0]
    # A closed year keeps the exact pair stable across monthly releases.
    assert "year = '2025'" in country["direct_sql"]
    assert "year = 2025" in country["odd_sql"]
    enduse = tables["enduse_annual"]["validations"][0]
    assert "year BETWEEN 2016 AND 2025" in enduse["odd_sql"]
    assert "'value_16'" in enduse["direct_sql"] and "'value_25'" in enduse["direct_sql"]


def test_census_foreign_trade_warnings_cover_trade_pitfalls() -> None:
    tables = _tables()
    country = "\n".join(tables["country_monthly"]["warnings"])
    assert "millions of U.S. dollars" in country
    assert "aggregates" in country
    assert "0.0" in country
    assert "cepii.baci" in country
    enduse = "\n".join(tables["enduse_annual"]["warnings"])
    assert "flow together with end_use_code" in enduse
    assert "roll forward" in enduse
    assert "'0000'" in enduse
