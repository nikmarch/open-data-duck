from __future__ import annotations

import re
from pathlib import Path

import duckdb

from odd.registry import load_registry
from odd.source_coverage import classify_source, load_plan, source_categories


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "irs.soi.migration"
NAMESPACE = "odd.irs_soi.latest"
BASE_URL = "https://www.irs.gov/pub/irs-soi/"
TABLE_IDS = ["county_inflow", "county_outflow", "state_inflow", "state_outflow"]
PAIRS = ["1112", "1213", "1314", "1415", "1516", "1617", "1718", "1819", "1920", "2021", "2122", "2223", "2324"]
BLOCKED_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
    "getvariable", "current_setting", "duckdb_settings", "duckdb_secrets",
}
# Published headers of each file family (identical across 2011-2012 .. 2023-2024).
PUBLISHED_COLUMNS = {
    "county_inflow": ["y2_statefips", "y2_countyfips", "y1_statefips", "y1_countyfips", "y1_state", "y1_countyname", "n1", "n2", "agi"],
    "county_outflow": ["y1_statefips", "y1_countyfips", "y2_statefips", "y2_countyfips", "y2_state", "y2_countyname", "n1", "n2", "agi"],
    "state_inflow": ["y2_statefips", "y1_statefips", "y1_state", "y1_state_name", "n1", "n2", "agi"],
    "state_outflow": ["y1_statefips", "y2_statefips", "y2_state", "y2_state_name", "n1", "n2", "agi"],
}
STEMS = {
    "county_inflow": "countyinflow",
    "county_outflow": "countyoutflow",
    "state_inflow": "stateinflow",
    "state_outflow": "stateoutflow",
}


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _table(table_id: str) -> dict:
    return next(table for table in _source()["tables"] if table["id"] == table_id)


def _discover(release: str) -> list[tuple]:
    sql = _source()["discovery"]["discover_sql"].replace("{release}", release)
    return duckdb.connect().execute(sql).fetchall()


def test_irs_soi_migration_is_a_keyless_public_domain_csv_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["license_url"] == "https://www.usa.gov/government-works"
    assert "17 U.S.C. §105" in source["attribution"]
    assert "IRS Statistics of Income" in source["attribution"]
    assert "Statistics of Income" in source["authority"]
    assert source["release"]["latest"]["url"].startswith("https://www.irs.gov/statistics/soi-tax-stats-migration-data")
    assert source["release"]["pinned"] == {"duckdb_setting": "irs_soi_migration_years", "example": "y2122"}
    assert duckdb.connect().execute(source["release"]["latest"]["resolve_sql"]).fetchall() == [("y2324",)]
    assert source["discovery"]["namespace"] == NAMESPACE
    assert [table["id"] for table in source["tables"]] == TABLE_IDS
    assert [table["ref"] for table in source["tables"]] == [f"{NAMESPACE}.{table_id}" for table_id in TABLE_IDS]
    for key in ("description", "homepage", "tags", "topics", "coverage", "cadence", "ai", "duckdb"):
        assert key not in source, key


def test_irs_soi_migration_discover_sql_is_source_controlled_safe() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]

    assert ";" not in discover_sql.rstrip().rstrip(";")
    tokens = set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower()))
    assert not tokens & BLOCKED_TOKENS
    for release in ("y2324", "y2122", "y1112"):
        for _, reader, path, _, _ in _discover(release):
            assert reader == "sql"
            assert ";" not in path
            assert not set(re.findall(r"[A-Za-z0-9_]+", path.lower())) & BLOCKED_TOKENS


def test_irs_soi_migration_discovery_reads_every_filing_year_pair_with_the_right_encoding() -> None:
    for pair in PAIRS:
        rows = _discover(f"y{pair}")
        assert [row[0] for row in rows] == TABLE_IDS
        encoding = "utf-8" if pair == "2324" else "latin-1"
        for name, _, path, layer, options in rows:
            assert layer is None and options is None
            assert f"read_csv('{BASE_URL}{STEMS[name]}{pair}.csv', header = true, encoding = '{encoding}', all_varchar = true)" in path
            # The path parses as exactly one statement in plain DuckDB.
            assert len(duckdb.connect().extract_statements(path)) == 1


def test_irs_soi_migration_discovery_ignores_foreign_releases_in_the_shared_namespace() -> None:
    """irs.soi.zip-code-income shares odd.irs_soi; its tax-year releases must not resolve here."""
    for release in ("2023", "2022", "y2425", "y1011", "latest", "x2324"):
        assert _discover(release) == []


def test_irs_soi_migration_facade_pads_fips_and_casts_measures() -> None:
    for name, _, path, _, _ in _discover("y2122"):
        assert "CAST(n1 AS BIGINT) AS n1, CAST(n2 AS BIGINT) AS n2, CAST(agi AS BIGINT) AS agi" in path
        for column in PUBLISHED_COLUMNS[name]:
            if column.endswith("statefips"):
                assert f"lpad({column}, 2, '0') AS {column}" in path
            elif column.endswith("countyfips"):
                assert f"lpad({column}, 3, '0') AS {column}" in path
            else:
                assert column in path


def test_irs_soi_migration_validation_pairs_match_issue() -> None:
    for table_id in TABLE_IDS:
        table = _table(table_id)
        validations = table["validations"]
        assert validations[0]["id"] == table["ref"]
        for validation in validations:
            assert validation["compare"] == "exact"
            assert validation["source_release"] in {"2023-2024", "2021-2022"}
            assert "INSTALL httpfs; LOAD httpfs;" in validation["direct_sql"]
            assert "odd." not in validation["direct_sql"]
            assert validation["odd_sql"].startswith("LOAD open_data_duck;\nATTACH ':memory:' AS odd (TYPE open_data_duck);\n")
            assert f"FROM {validation['id']}" in validation["odd_sql"]
            assert "httpfs" not in validation["odd_sql"]
            for sql in (validation["direct_sql"], validation["odd_sql"]):
                assert f"LIMIT {validation['limit']};" in sql
                assert "ORDER BY n1 DESC" in sql

    travis = _table("county_inflow")["validations"][0]
    assert travis["release"] == "latest"
    assert f"read_csv('{BASE_URL}countyinflow2324.csv')" in travis["direct_sql"]
    for sql in (travis["direct_sql"], travis["odd_sql"]):
        assert "WHERE y2_statefips = '48' AND y2_countyfips = '453'" in sql
        assert "ORDER BY n1 DESC, y1_statefips, y1_countyfips" in sql

    pinned = _table("county_inflow")["validations"][1]
    assert pinned["id"] == "odd.irs_soi.y2122.county_inflow"
    assert pinned["release"] == "y2122"
    assert "encoding = 'latin-1'" in pinned["direct_sql"]
    assert "lpad(y2_countyfips, 3, '0') = '013'" in pinned["direct_sql"]
    assert "WHERE y2_statefips = '35' AND y2_countyfips = '013'" in pinned["odd_sql"]


def test_irs_soi_migration_columns_hints_are_published_headers() -> None:
    """The source-contract canary checks every columns_hint key as a real column name."""
    for table_id in TABLE_IDS:
        hint = _table(table_id)["columns_hint"]
        assert set(hint) == set(PUBLISHED_COLUMNS[table_id]), table_id
        assert all(isinstance(value, str) for value in hint.values())


def test_irs_soi_migration_warnings_cover_summary_rows_suppression_and_overlap() -> None:
    inflow = "\n".join(_table("county_inflow")["warnings"]).casefold()
    assert "non-migrants" in inflow
    assert "-1" in inflow and "suppressed" in inflow
    assert "y1_statefips <= '56'" in inflow
    assert "new matching series" in inflow
    assert "irs.soi.zip-code-income" in inflow
    assert "latin-1" in inflow and "bom" in inflow

    outflow = "\n".join(_table("county_outflow")["warnings"]).casefold()
    assert "irs.soi.zip-code-income" in outflow
    state = "\n".join(_table("state_inflow")["warnings"]).casefold()
    assert "y1_state_name" in state


def test_irs_soi_migration_warnings_are_strings_not_split_lists() -> None:
    """Unquoted commas or colons in YAML inline lists silently split or re-type prose items."""
    for table in _source()["tables"]:
        for key in ("ask_for", "warnings"):
            items = table[key]
            assert isinstance(items, list) and items
            assert all(isinstance(item, str) and len(item) > 20 for item in items), (table["id"], key)


def test_irs_soi_migration_is_classified_as_us_finance_fiscal() -> None:
    plan = load_plan(Path("docs/source-coverage.yml"))
    assert classify_source(SOURCE_ID, source_categories(SOURCE_ID), plan.classify) == ("finance-fiscal", "us-national")
