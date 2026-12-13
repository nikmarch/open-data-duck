from __future__ import annotations

import os
import re
from pathlib import Path

import duckdb
import pytest

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "cms.nppes"
LISTING_URL = "https://download.cms.gov/nppes/NPI_Files.html"
NAMESPACE = "odd.cms_nppes.latest"
TABLE_MEMBERS = {
    "npidata": "npidata",
    "practice_locations": "pl",
    "other_names": "othername",
    "endpoints": "endpoint",
}
# Mirrors ValidateSourceControlledSql in the native extension, which tokenizes on
# every non-alphanumeric character without respecting string literals.
BLOCKED_SOURCE_SQL_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
    "getvariable", "current_setting", "duckdb_settings", "duckdb_secrets",
}


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _tokens(sql: str) -> set[str]:
    return set(re.findall(r"[a-z0-9_]+", sql.lower()))


def test_cms_nppes_declares_weekly_zipfs_facades_with_table_validations() -> None:
    source = _source()
    tables = {table["id"]: table for table in source["tables"]}

    assert source["status"] == "candidate"
    assert source["requirements"] == {"duckdb_extensions": ["httpfs", {"name": "zipfs", "repository": "community"}]}
    assert source["release"]["latest"]["url"] == LISTING_URL
    assert source["release"]["pinned"] == {"duckdb_setting": "cms_nppes_weekly_release", "example": "113026_120626"}
    assert source["discovery"]["namespace"] == NAMESPACE
    assert list(tables) == list(TABLE_MEMBERS)

    for table_id, member in TABLE_MEMBERS.items():
        table = tables[table_id]
        ref = f"{NAMESPACE}.{table_id}"
        assert table["ref"] == ref
        assert "NPI" in table["columns_hint"]
        [validation] = table["validations"]
        assert validation["id"] == ref
        assert validation["source_release_floats"] is True
        assert "INSTALL zipfs FROM community;" in validation["direct_sql"]
        assert f"read_text('{LISTING_URL}')" in validation["direct_sql"]
        assert f"/{member}_pfile_????????-????????.csv'" in validation["direct_sql"]
        assert f"FROM {ref}" in validation["odd_sql"]
        assert "zip://" not in validation["odd_sql"]

    warnings = "\n".join(tables["npidata"]["warnings"]).casefold()
    for fragment in ["weekly incremental", "1.1 gb", "http 416", "five weeks", "mm/dd/yyyy", "_15", "ein"]:
        assert fragment in warnings


def test_cms_nppes_source_controlled_sql_passes_native_token_blocklist() -> None:
    source = _source()
    for sql in [source["discovery"]["discover_sql"], source["release"]["latest"]["resolve_sql"]]:
        assert not _tokens(sql) & BLOCKED_SOURCE_SQL_TOKENS
        assert ";" not in sql.strip().rstrip(";")


def test_cms_nppes_discovery_globs_data_members_not_fileheaders() -> None:
    discover_sql = _source()["discovery"]["discover_sql"].replace("{release}", "113026_120626")
    rows = duckdb.connect().execute(discover_sql).fetchall()

    assert [row[0] for row in rows] == list(TABLE_MEMBERS)
    for name, reader, path, layer, reader_options in rows:
        member = TABLE_MEMBERS[name]
        assert reader == "read_csv"
        assert layer is None
        assert reader_options == '{"header":true,"all_varchar":true}'
        assert path == (
            "zip://https://download.cms.gov/nppes/NPPES_Data_Dissemination_113026_120626_Weekly_V2.zip/"
            f"{member}_pfile_????????-????????.csv"
        )

    glob = re.compile(r"^[a-z]+_pfile_[0-9]{8}-[0-9]{8}\.csv$")
    assert glob.match("npidata_pfile_20261130-20261206.csv")
    assert not glob.match("npidata_pfile_20261130-20261206_fileheader.csv")


def test_cms_nppes_resolve_sql_picks_newest_weekly_across_year_boundary(tmp_path: Path) -> None:
    listing = tmp_path / "NPI_Files.html"
    listing.write_text(
        "\n".join(
            [
                "<a id='DDSMTH.ZIP.D' href='./NPPES_Data_Dissemination_November_2026_V2.zip'>monthly</a>",
                "<a id='DDSWKLY.ZIP.D' href='./NPPES_Data_Dissemination_121426_122026_Weekly_V2.zip'>w</a>",
                "<a id='DDSWKLY.ZIP.D' href='./NPPES_Data_Dissemination_122826_010327_Weekly_V2.zip'>w</a>",
                "<a id='DDSWKLY.ZIP.D' href='./NPPES_Data_Dissemination_010427_011027_Weekly_V2.zip'>w</a>",
                "<a id='DDSWKLY.ZIP.D' href='./NPPES_Data_Dissemination_122126_122726_Weekly_V2.zip'>w</a>",
            ]
        )
    )
    resolve_sql = _source()["release"]["latest"]["resolve_sql"].replace(LISTING_URL, str(listing))

    assert duckdb.connect().execute(resolve_sql).fetchone() == ("010427_011027",)


@pytest.mark.skipif(
    os.environ.get("ODD_DUCKDB_NETWORK_TESTS") != "1",
    reason="set ODD_DUCKDB_NETWORK_TESTS=1 to read the live NPPES weekly ZIP through community zipfs",
)
def test_cms_nppes_live_weekly_members_expose_documented_columns() -> None:
    source = _source()
    connection = duckdb.connect()
    connection.execute("INSTALL httpfs; LOAD httpfs; INSTALL zipfs FROM community; LOAD zipfs;")
    release = connection.execute(source["release"]["latest"]["resolve_sql"]).fetchone()[0]
    rows = connection.execute(source["discovery"]["discover_sql"].replace("{release}", release)).fetchall()
    hints = {table["id"]: table["columns_hint"] for table in source["tables"]}
    for name, _reader, path, _layer, _options in rows:
        relation = connection.execute(f"SELECT * FROM read_csv('{path}', header = true, all_varchar = true) LIMIT 0")
        observed = {column[0] for column in relation.description}
        assert set(hints[name]) <= observed, name
