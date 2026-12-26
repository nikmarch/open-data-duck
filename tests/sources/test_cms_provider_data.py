from __future__ import annotations

import re
from pathlib import Path

import duckdb

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "cms.provider-data"
NAMESPACE = "odd.cms_provider_data.latest"
METASTORE = "https://data.cms.gov/provider-data/api/1/metastore/schemas/dataset/items/"
TABLES = {
    "hospital_general_information": "xubh-q36u",
    "nursing_home_provider_info": "4pq5-n9py",
}
SOURCE_SQL_BLOCKLIST = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
    "getvariable", "current_setting", "duckdb_settings", "duckdb_secrets",
}


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def test_cms_provider_data_declares_two_metastore_resolved_csv_facades() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["discovery"]["namespace"] == NAMESPACE
    assert source["release"]["pinned"]["duckdb_setting"] == "cms_provider_data_release"
    assert [table["id"] for table in source["tables"]] == list(TABLES)
    for table in source["tables"]:
        ref = f"{NAMESPACE}.{table['id']}"
        validation = table["validations"][0]
        assert table["ref"] == ref
        assert validation["id"] == ref
        assert validation["source_release_floats"] is True
        assert f"FROM {ref}" in validation["odd_sql"]
        assert f"{METASTORE}{TABLES[table['id']]}" in validation["direct_sql"]
        assert f"{METASTORE}{TABLES[table['id']]}" in source["discovery"]["discover_sql"]


def test_cms_provider_data_opts_into_odd_http_identity_for_the_cms_host() -> None:
    """data.cms.gov returns 403 to DuckDB's default User-Agent; the engine's
    http.identify sends ODD's own identifying agent under this scope only."""
    source = _source()

    assert source["http"] == {"identify": True, "scopes": ["https://data.cms.gov/"]}
    for table in source["tables"]:
        assert "http.identify" in " ".join(table["warnings"])
        # The direct control mirrors the engine's agent: version plus maintainer e-mail, no URL.
        assert "EXTRA_HTTP_HEADERS MAP {'User-Agent': 'open-data-duck/dev (nik@marchen.co)'}" in table["validations"][0]["direct_sql"]
        assert "github.com" not in table["validations"][0]["direct_sql"]


def test_cms_provider_data_nursing_home_pair_downloads_whole_files_without_a_user_set() -> None:
    """The nursing-home CSV answers range requests with the whole file. The direct control sets
    force_download; the facade gets it from discovery.force_download (#1434)."""
    source = _source()
    hospital, nursing = source["tables"]

    assert source["discovery"]["force_download"] is True
    assert "SET force_download = true;" in nursing["validations"][0]["direct_sql"]
    assert "force_download" not in nursing["validations"][0]["odd_sql"]
    assert "force_download" not in " ".join(nursing["warnings"])
    assert "downloads the whole" in " ".join(nursing["warnings"])
    assert "force_download" not in hospital["validations"][0]["odd_sql"]


def test_cms_provider_data_source_controlled_sql_avoids_native_blocklist() -> None:
    """The native validator tokenizes on non-alphanumerics without respecting
    literals, so even a URL or alias containing a blocked word fails sqllogictest."""
    source = _source()
    for sql in (source["discovery"]["discover_sql"], source["release"]["latest"]["resolve_sql"]):
        tokens = set(re.findall(r"[A-Za-z0-9_]+", sql.lower()))
        assert not tokens & SOURCE_SQL_BLOCKLIST
        assert sql.strip().rstrip(";").count(";") == 0


def test_cms_provider_data_discover_sql_parses_and_returns_six_columns_offline() -> None:
    """Shape check without the network: swap the metastore reads for literal rows
    and make sure the rest of the discovery SQL binds to the engine's row contract."""
    source = _source()
    sql = source["discovery"]["discover_sql"]
    for dataset_id in TABLES.values():
        sql = sql.replace(
            f"read_json('{METASTORE}{dataset_id}')",
            f"(SELECT [{{'downloadURL': 'https://data.cms.gov/{dataset_id}.csv'}}] AS distribution)",
        )
    connection = duckdb.connect(":memory:")
    try:
        rows = connection.execute(sql).fetchall()
        columns = [column[0] for column in connection.description]
    finally:
        connection.close()
    assert columns == ["name", "reader", "path", "layer", "reader_options"]
    assert [(row[0], row[1], row[2]) for row in rows] == [
        ("hospital_general_information", "read_csv", "https://data.cms.gov/xubh-q36u.csv"),
        ("nursing_home_provider_info", "read_csv", "https://data.cms.gov/4pq5-n9py.csv"),
    ]
    assert all(row[4] == '{"header":true,"all_varchar":true}' for row in rows)
