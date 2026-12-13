from __future__ import annotations

import re
from pathlib import Path

import duckdb

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "bea.regional.personal-income"
NAMESPACE = "odd.bea_regional.latest"
ARCHIVE_BASE = "zip://https://apps.bea.gov/regional/zip/"
MEMBERS = {
    "county_personal_income_components": "CAINC4.zip/CAINC4__ALL_AREAS_1969_2025.csv",
    "county_personal_income_summary": "CAINC1.zip/CAINC1__ALL_AREAS_1969_2025.csv",
    "state_personal_income_summary": "SAINC.zip/SAINC1__ALL_AREAS_1929_2025.csv",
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


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _discovered_paths() -> dict[str, str]:
    """Run discover_sql offline (it touches no network) and return the nested facade SQL per table."""
    rows = duckdb.connect().execute(_source()["discovery"]["discover_sql"]).fetchall()
    assert [row[0] for row in rows] == sorted(MEMBERS)
    for name, reader, path in rows:
        assert reader == "sql", name
        assert isinstance(path, str), name
    return {name: path for name, _, path in rows}


def test_bea_regional_declares_three_pinned_zipfs_tables() -> None:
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
        assert table["ask_for"]
        assert any("TRY_CAST" in warning for warning in table["warnings"]), table_id
        assert any("Smoke sample:" in warning for warning in table["warnings"]), table_id
        for hinted in ("geo_fips", "line_code", "2025"):
            assert hinted in table["columns_hint"], (table_id, hinted)

        assert len(table["validations"]) == 1
        validation = table["validations"][0]
        assert validation["id"] == ref
        assert validation["release"] == "latest"
        assert validation["source_release"] == "2025"
        assert validation["compare"] == "exact"
        assert "INSTALL zipfs FROM community;" in validation["direct_sql"]
        assert f"'{ARCHIVE_BASE}{MEMBERS[table_id]}'" in validation["direct_sql"]
        assert READER_OPTIONS in validation["direct_sql"]
        assert "strict_mode" not in validation["direct_sql"]
        assert f"FROM {ref}" in validation["odd_sql"]
        assert "zipfs" not in validation["odd_sql"]
        assert "read_csv" not in validation["odd_sql"]

    for fragment in ["per-capita personal income", "population", "(na)", "51901", "revised", "millions of dollars"]:
        assert fragment in rendered_metadata, fragment


def test_bea_regional_discover_sql_is_sandbox_safe() -> None:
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


def test_bea_regional_facade_sql_binds_offline_against_bea_csv_layout(tmp_path: Path) -> None:
    """Swap the remote ZIP member for a tiny local CSV with BEA's real layout, including footer rows."""
    csv_path = tmp_path / "CAINC1__ALL_AREAS_1969_2025.csv"
    csv_path.write_text(
        '"GeoFIPS","GeoName","Region","TableName","LineCode","IndustryClassification","Description","Unit","2024","2025"\n'
        '" 00000","United States"," ","CAINC1",3,"...","Per capita personal income (dollars) 2/","Dollars","74000","77028"\n'
        '" 02170","Matanuska-Susitna Borough, AK",8,"CAINC1",3,"...","Per capita personal income (dollars) 2/","Dollars","(NA)","65967"\n'
        '"Note: See the included footnote file."\n'
        '"CAINC1: County personal income summary"\n'
        '"Last updated: December 2, 2026"\n'
        '"U.S. Bureau of Economic Analysis"\n',
        encoding="latin-1",
    )
    path = _discovered_paths()["county_personal_income_summary"]
    offline_sql = path.replace(f"{ARCHIVE_BASE}{MEMBERS['county_personal_income_summary']}", str(csv_path))
    assert offline_sql != path

    con = duckdb.connect()
    described = con.execute(f"DESCRIBE {offline_sql}").fetchall()
    types = {row[0]: row[1] for row in described}
    assert list(types) == [*FACADE_COLUMNS, "2024", "2025"]
    assert types["line_code"] == "INTEGER"
    assert types["geo_fips"] == "VARCHAR"
    assert types["2025"] == "VARCHAR"

    rows = con.execute(f"SELECT geo_fips, geo_name, region, line_code, \"2024\", \"2025\" FROM ({offline_sql}) ORDER BY geo_fips").fetchall()
    assert rows == [
        ("00000", "United States", "", 3, "74000", "77028"),
        ("02170", "Matanuska-Susitna Borough, AK", "8", 3, "(NA)", "65967"),
    ]
