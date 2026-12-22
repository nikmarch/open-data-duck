from __future__ import annotations

import re
from pathlib import Path

import duckdb

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "bea.regional.gdp"
SIBLING_SOURCE_ID = "bea.regional.personal-income"
NAMESPACE = "odd.bea_regional.latest"
ARCHIVE_BASE = "zip://https://apps.bea.gov/regional/zip/"
MEMBERS = {
    "county_gdp_summary": "CAGDP1.zip/CAGDP1__ALL_AREAS_2001_2025.csv",
    "state_quarterly_gdp_summary": "SQGDP.zip/SQGDP1__ALL_AREAS_2005_2026.csv",
}
SOURCE_RELEASES = {
    "county_gdp_summary": "2025",
    "state_quarterly_gdp_summary": "2026:Q2",
}
READER_OPTIONS = "header = true, delim = ',', quote = '\"', all_varchar = true, encoding = 'latin-1', null_padding = true"
FACADE_COLUMNS = [
    "geo_fips",
    "geo_name",
    "region",
    "table_name",
    "line_code",
    "industry_classification",
    "description",
    "unit",
]
BLOCKED_SOURCE_SQL_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
    "getvariable", "current_setting", "duckdb_settings", "duckdb_secrets",
}
# Native reader-option allowlist: strict_mode is not in it, so the facade must not rely on it.
NATIVE_SAFE_READER_OPTIONS = {
    "all_varchar", "auto_detect", "columns", "compression", "dateformat", "delim", "encoding", "escape",
    "header", "ignore_errors", "max_line_size", "names", "new_line", "null_padding", "nullstr", "quote",
    "sample_size", "sep", "skip", "timestampformat",
}


def _sources() -> dict[str, dict]:
    registry = load_registry(REGISTRY_PATH)
    return {source["id"]: source for source in registry["sources"]}


def _source() -> dict:
    return _sources()[SOURCE_ID]


def _discovered_paths() -> dict[str, str]:
    """Run discover_sql offline (it touches no network) and return the nested facade SQL per table."""
    rows = duckdb.connect().execute(_source()["discovery"]["discover_sql"]).fetchall()
    assert [row[0] for row in rows] == sorted(MEMBERS)
    for name, reader, path in rows:
        assert reader == "sql", name
        assert isinstance(path, str), name
    return {name: path for name, _, path in rows}


def test_bea_regional_gdp_declares_two_pinned_zipfs_tables() -> None:
    source = _source()
    rendered_metadata = "\n".join(
        [
            source["name"],
            source["authority"],
            source["attribution"],
            *(table["description"] for table in source["tables"]),
            *("\n".join(table["warnings"]) for table in source["tables"]),
        ]
    ).casefold()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["requirements"] == {"duckdb_extensions": [{"name": "zipfs", "repository": "community"}]}
    assert source["license_url"] == "https://www.bea.gov/help/guidelines-for-citing-bea"
    assert "public domain" in source["attribution"]
    assert "do not imply bea endorsement" in source["attribution"].casefold()
    for legacy_field in ("duckdb", "description", "homepage", "ai", "tags", "topics"):
        assert legacy_field not in source
    assert source["discovery"]["namespace"] == NAMESPACE

    tables = {table["id"]: table for table in source["tables"]}
    assert set(tables) == set(MEMBERS)
    for table_id, table in tables.items():
        ref = f"{NAMESPACE}.{table_id}"
        assert table["ref"] == ref
        assert table["rows_basis"] == "full"
        assert table["rows_estimate"] > 0
        assert table["ask_for"]
        assert any("TRY_CAST" in warning for warning in table["warnings"]), table_id
        assert any("Smoke sample:" in warning for warning in table["warnings"]), table_id
        latest_period = SOURCE_RELEASES[table_id]
        for hinted in ("geo_fips", "line_code", "unit", latest_period):
            assert hinted in table["columns_hint"], (table_id, hinted)

        assert len(table["validations"]) == 1
        validation = table["validations"][0]
        assert validation["id"] == ref
        assert validation["release"] == "latest"
        assert validation["source_release"] == latest_period
        assert validation["compare"] == "exact"
        assert validation["limit"] == 4
        assert "INSTALL zipfs FROM community;" in validation["direct_sql"]
        assert f"'{ARCHIVE_BASE}{MEMBERS[table_id]}'" in validation["direct_sql"]
        assert READER_OPTIONS in validation["direct_sql"]
        assert "strict_mode" not in validation["direct_sql"]
        assert f'"{latest_period}"' in validation["direct_sql"]
        assert f"FROM {ref}" in validation["odd_sql"]
        assert f'"{latest_period}"' in validation["odd_sql"]
        assert "zipfs" not in validation["odd_sql"]
        assert "read_csv" not in validation["odd_sql"]

    for fragment in ["real gdp", "current-dollar gdp", "chained 2017 dollars", "quantity index", "(na)", "51901", "revised", "millions", "thousands", "glob"]:
        assert fragment in rendered_metadata, fragment


def test_bea_regional_gdp_shares_namespace_with_personal_income_without_table_collisions() -> None:
    """Both BEA regional sources expose odd.bea_regional.latest.*; the replacement scan walks sources in order, so refs must stay disjoint."""
    sources = _sources()
    sibling = sources[SIBLING_SOURCE_ID]
    assert sibling["discovery"]["namespace"] == NAMESPACE
    own_refs = {table["ref"] for table in _source()["tables"]}
    sibling_refs = {table["ref"] for table in sibling["tables"]}
    assert own_refs == {f"{NAMESPACE}.{table_id}" for table_id in MEMBERS}
    assert not own_refs & sibling_refs, own_refs & sibling_refs
    other_namespace_owners = sorted(
        source_id
        for source_id, source in sources.items()
        if isinstance(source.get("discovery"), dict) and source["discovery"].get("namespace") == NAMESPACE
    )
    assert other_namespace_owners == sorted([SOURCE_ID, SIBLING_SOURCE_ID])


def test_bea_regional_gdp_discover_sql_is_sandbox_safe() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]
    assert ";" not in discover_sql.rstrip().rstrip(";")
    assert not set(re.findall(r"[A-Za-z0-9_]+", discover_sql.casefold())) & BLOCKED_SOURCE_SQL_TOKENS

    for name, path in _discovered_paths().items():
        assert ";" not in path, name
        assert not set(re.findall(r"[A-Za-z0-9_]+", path.casefold())) & BLOCKED_SOURCE_SQL_TOKENS, name
        assert f"read_csv('{ARCHIVE_BASE}{MEMBERS[name]}',\n" in path, name
        options = set(re.findall(r"\b([a-z_]+) = ", path.split("read_csv(", 1)[1]))
        assert options <= NATIVE_SAFE_READER_OPTIONS, (name, options - NATIVE_SAFE_READER_OPTIONS)
        assert "WHERE LineCode IS NOT NULL" in path, name

    paths = _discovered_paths()
    # Quarter columns look like 2005:Q1; the annual county table keeps the four-digit year pattern.
    assert "COLUMNS('^[0-9][0-9][0-9][0-9]:Q[1-4]$')" in paths["state_quarterly_gdp_summary"]
    assert "COLUMNS('^[0-9][0-9][0-9][0-9]$')" in paths["county_gdp_summary"]


def _write_bea_csv(path: Path, table_name: str, period_header: str, rows: list[str], footer_title: str) -> None:
    path.write_text(
        f'"GeoFIPS","GeoName","Region","TableName","LineCode","IndustryClassification","Description","Unit",{period_header}\n'
        + "".join(f"{row}\n" for row in rows)
        + '"Note: See the included footnote file."\n'
        + f'"{footer_title}"\n'
        + '"Last updated: September 30, 2026-- new statistics for 2026:Q2; revised statistics for 2018:Q1-2026:Q1."\n'
        + '"U.S. Bureau of Economic Analysis"\n',
        encoding="latin-1",
    )


def test_bea_regional_gdp_state_quarterly_facade_sql_binds_offline_against_bea_csv_layout(tmp_path: Path) -> None:
    """Swap the remote ZIP member for a tiny local CSV with BEA's real layout, including quarter headers and footer rows."""
    csv_path = tmp_path / "SQGDP1__ALL_AREAS_2005_2026.csv"
    _write_bea_csv(
        csv_path,
        "SQGDP1",
        '"2026:Q1","2026:Q2"',
        [
            '" 00000","United States"," ","SQGDP1",3,"...","Current-dollar GDP (millions of current dollars)","Millions of current dollars","31906274.0","32563030.0"',
            '" 02000","Alaska",8,"SQGDP1",1,"...","Real GDP (millions of chained 2017 dollars) 1/","Millions of chained 2017 dollars","(NA)","54891.2"',
        ],
        "SQGDP1: State quarterly gross domestic product (GDP) summary ",
    )
    path = _discovered_paths()["state_quarterly_gdp_summary"]
    offline_sql = path.replace(f"{ARCHIVE_BASE}{MEMBERS['state_quarterly_gdp_summary']}", str(csv_path))
    assert offline_sql != path

    con = duckdb.connect()
    described = con.execute(f"DESCRIBE {offline_sql}").fetchall()
    types = {row[0]: row[1] for row in described}
    assert list(types) == [*FACADE_COLUMNS, "2026:Q1", "2026:Q2"]
    assert types["line_code"] == "INTEGER"
    assert types["geo_fips"] == "VARCHAR"
    assert types["2026:Q2"] == "VARCHAR"

    rows = con.execute(
        f'SELECT geo_fips, geo_name, region, line_code, unit, "2026:Q1", "2026:Q2" FROM ({offline_sql}) ORDER BY geo_fips'
    ).fetchall()
    assert rows == [
        ("00000", "United States", "", 3, "Millions of current dollars", "31906274.0", "32563030.0"),
        ("02000", "Alaska", "8", 1, "Millions of chained 2017 dollars", "(NA)", "54891.2"),
    ]


def test_bea_regional_gdp_county_facade_sql_binds_offline_against_bea_csv_layout(tmp_path: Path) -> None:
    csv_path = tmp_path / "CAGDP1__ALL_AREAS_2001_2025.csv"
    _write_bea_csv(
        csv_path,
        "CAGDP1",
        '"2024","2025"',
        [
            '" 02020","Anchorage Municipality, AK",8,"CAGDP1",3,"...","Current-dollar GDP (thousands of current dollars)","Thousands of dollars","31500000","33074628"',
            '" 51901","Albemarle + Charlottesville, VA",5,"CAGDP1",3,"...","Current-dollar GDP (thousands of current dollars)","Thousands of dollars","(D)","(NA)"',
        ],
        "CAGDP1: County gross domestic product (GDP) summary ",
    )
    path = _discovered_paths()["county_gdp_summary"]
    offline_sql = path.replace(f"{ARCHIVE_BASE}{MEMBERS['county_gdp_summary']}", str(csv_path))
    assert offline_sql != path

    con = duckdb.connect()
    described = con.execute(f"DESCRIBE {offline_sql}").fetchall()
    types = {row[0]: row[1] for row in described}
    assert list(types) == [*FACADE_COLUMNS, "2024", "2025"]
    assert types["line_code"] == "INTEGER"
    assert types["2025"] == "VARCHAR"

    rows = con.execute(f'SELECT geo_fips, geo_name, region, line_code, "2024", "2025" FROM ({offline_sql}) ORDER BY geo_fips').fetchall()
    assert rows == [
        ("02020", "Anchorage Municipality, AK", "8", 3, "31500000", "33074628"),
        ("51901", "Albemarle + Charlottesville, VA", "5", 3, "(D)", "(NA)"),
    ]
