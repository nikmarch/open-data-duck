from __future__ import annotations

import re
from pathlib import Path

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "bfs_ch.pks"
NAMESPACE = "odd.bfs_ch_pks.latest"
SDMX_BASE = "https://disseminate.stats.swiss/rest/data/CH1.PKS,"
TABLES = {
    "offences": {
        "cube_url": f"{SDMX_BASE}DF_PKS_OFFENCES,1.0.0/all?format=csvfile",
        "label_urls": [
            f"{SDMX_BASE}DF_PKS_OFFENCES,1.0.0/8100.._T._T.A?startPeriod=2025&format=csvfilewithlabels",
            f"{SDMX_BASE}DF_PKS_OFFENCES,1.0.0/._S_311_0._T._T.A?startPeriod=2025&format=csvfilewithlabels",
        ],
        "columns": [
            "canton_code", "canton", "offence_code", "article", "attempt", "completion_level",
            "clarification", "clarification_level", "year", "offences", "obs_status",
        ],
        "measure": "offences",
        "direct_key": "1+8100._S_311_0+311_0__art_140._T._T+1.A?startPeriod=2024",
        "order_by": ["canton_code", "offence_code", "clarification", "year"],
    },
    "defendants_canton": {
        "cube_url": f"{SDMX_BASE}DF_PKS_DEFENDANTS,1.0.0/._S_311_0....A?format=csvfile",
        "label_urls": [
            f"{SDMX_BASE}DF_PKS_DEFENDANTS,1.0.0/8100._S_311_0._T...A?startPeriod=2025&format=csvfilewithlabels",
            f"{SDMX_BASE}DF_PKS_DEFENDANTS,1.0.0/._S_311_0._T._T._T.A?startPeriod=2025&format=csvfilewithlabels",
        ],
        "columns": [
            "canton_code", "canton", "offence_code", "sex", "sex_label", "age_group", "age_group_label",
            "residence_status", "residence_status_label", "year", "defendants", "obs_status",
        ],
        "measure": "defendants",
        "direct_key": "8100._S_311_0._T._T..A?startPeriod=2024",
        "order_by": ["residence_status", "year"],
    },
    "defendants_article": {
        "cube_url": f"{SDMX_BASE}DF_PKS_DEFENDANTS,1.0.0/8100..._T..A?format=csvfile",
        "label_urls": [
            f"{SDMX_BASE}DF_PKS_DEFENDANTS,1.0.0/8100.._T._T..A?startPeriod=2025&format=csvfilewithlabels",
        ],
        "columns": [
            "canton_code", "canton", "offence_code", "article", "sex", "sex_label",
            "residence_status", "residence_status_label", "year", "defendants", "obs_status",
        ],
        "measure": "defendants",
        "direct_key": "8100.311_0__art_111-113_116+311_0__art_140._T._T..A?startPeriod=2025",
        "order_by": ["offence_code", "residence_status"],
    },
}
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


def test_bfs_ch_pks_is_a_keyless_terms_by_sdmx_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["license_url"] == "https://opendata.swiss/en/terms-of-use#terms_by"
    assert "Swiss Federal Statistical Office" in source["authority"]
    assert "Police Crime Statistics" in source["authority"]
    assert "DF_PKS_OFFENCES / DF_PKS_DEFENDANTS" in source["attribution"]
    assert "terms_by" in source["attribution"]
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert "auth" not in source
    assert source["release"]["latest"]["url"] == TABLES["offences"]["cube_url"]
    assert source["discovery"]["namespace"] == NAMESPACE
    assert list(_tables()) == list(TABLES)


def test_bfs_ch_pks_discover_sql_reads_code_csv_and_joins_labels() -> None:
    blocks = _discover_blocks()
    assert list(blocks) == list(TABLES)
    for table_id, expected in TABLES.items():
        block = blocks[table_id]
        # The cube slice is the code-only CSV with a typed column list; labels come from small labelled requests.
        assert f"read_csv(''{expected['cube_url']}'', header = true," in block
        assert "''OBS_VALUE'': ''BIGINT''" in block
        assert "''TIME_PERIOD'': ''INTEGER''" in block
        assert "''CANTON'': ''INTEGER''" in block
        for url in expected["label_urls"]:
            assert f"read_csv(''{url}'', header = true, all_varchar = true)" in block
        assert block.count("format=csvfilewithlabels") == len(expected["label_urls"])
        assert "LEFT JOIN" in block
        assert f"OBS_VALUE AS {expected['measure']}" in block
        assert "OBS_STATUS AS obs_status" in block
        assert "TIME_PERIOD AS year" in block
        for column in expected["columns"]:
            assert re.search(rf"\b{column}\b", block), (table_id, column)
    assert "WHEN ''0'' THEN ''Completed'' WHEN ''1'' THEN ''Attempted''" in blocks["offences"]
    assert "WHEN ''0'' THEN ''Uncleared'' WHEN ''1'' THEN ''Cleared''" in blocks["offences"]
    assert "WHEN ''1'' THEN ''Male'' WHEN ''2'' THEN ''Female''" in blocks["defendants_canton"]
    assert "''Switzerland'' AS canton" in blocks["defendants_article"]


def test_bfs_ch_pks_discover_sql_passes_native_source_sql_guard() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]
    assert ";" not in discover_sql
    tokens = set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower()))
    assert not tokens & BLOCKED_SOURCE_SQL_TOKENS
    assert discover_sql.count("AS path") == len(TABLES)


def test_bfs_ch_pks_tables_have_matching_validation_pairs() -> None:
    for table_id, table in _tables().items():
        expected = TABLES[table_id]
        assert table["ref"] == f"{NAMESPACE}.{table_id}"
        assert list(table["columns_hint"]) == expected["columns"]
        assert table["rows_basis"] == "full"
        assert table["rows_estimate"] > 0
        assert table["ask_for"]
        assert any("Smoke sample on 2026-12-23" in warning for warning in table["warnings"])

        (validation,) = table["validations"]
        assert validation["id"] == table["ref"]
        assert validation["release"] == "latest"
        assert validation["source_release_floats"] is True
        assert validation["compare"] == "exact"
        assert validation["order_by"] == expected["order_by"]
        assert validation["limit"] == 10
        dataflow = "DF_PKS_OFFENCES" if table_id == "offences" else "DF_PKS_DEFENDANTS"
        direct_url = f"{SDMX_BASE}{dataflow},1.0.0/{expected['direct_key']}&format=csvfilewithlabels"
        assert f"read_csv('{direct_url}', header = true)" in validation["direct_sql"]
        assert validation["direct_sql"].startswith("LOAD httpfs;")
        assert f"FROM {table['ref']}" in validation["odd_sql"]
        assert "read_csv" not in validation["odd_sql"]
        order_by = f"ORDER BY {', '.join(expected['order_by'])}"
        assert "SET force_download = true;" in validation["direct_sql"]
        assert "force_download" not in validation["odd_sql"]
        for sql in (validation["direct_sql"], validation["odd_sql"]):
            assert order_by in sql
            assert sql.rstrip().endswith("LIMIT 10;")
            assert f" AS year" in sql or " year" in sql
        # The direct control selects the SDMX columns under the facade names so the gate compares like with like.
        assert "TIME_PERIOD AS year" in validation["direct_sql"]
        assert f"OBS_VALUE AS {expected['measure']}" in validation["direct_sql"]
        assert validation["odd_sql"].split("ORDER BY", 1)[1] == validation["direct_sql"].split("ORDER BY", 1)[1]


def test_bfs_ch_pks_direct_controls_use_keyed_requests_not_the_facade_join() -> None:
    for table in _tables().values():
        direct = table["validations"][0]["direct_sql"]
        assert "format=csvfile'" not in direct
        assert "LEFT JOIN" not in direct
        assert "startPeriod=" in direct
    offences = _tables()["offences"]["validations"][0]
    assert "attempt = '_T' AND clarification IN ('_T', '1')" in offences["odd_sql"]
    canton = _tables()["defendants_canton"]["validations"][0]
    assert "sex = '_T' AND age_group = '_T'" in canton["odd_sql"]
    article = _tables()["defendants_article"]["validations"][0]
    assert "sex = '_T' AND year = 2025" in article["odd_sql"]


def test_bfs_ch_pks_warns_about_nesting_and_suppression_and_reads_whole_files() -> None:
    # disseminate.stats.swiss rejects HEAD and range GETs; the source declares it and the facade downloads whole.
    assert _source()["discovery"]["force_download"] is True
    tables = _tables()
    for table_id in TABLES:
        warnings = "\n".join(tables[table_id]["warnings"])
        assert "force_download" not in warnings
        assert "whole" in warnings and "cube" in warnings
        assert "'_T'" in warnings
        assert "terms_by" in warnings
        assert "each March" in warnings
    offences = "\n".join(tables["offences"]["warnings"])
    assert "Never sum across levels" in offences
    assert "311_0__art_139__pol_" in offences
    assert "Swiss Criminal Code (SCC/StGB) only" in offences
    assert "eurostat.crime" in offences
    assert "Materialize it once" in offences
    canton = "\n".join(tables["defendants_canton"]["warnings"])
    assert "counted once per canton and year" in canton
    assert "suppressed" in canton and "obs_status 'Q'" in canton
    assert "Do not divide offences by defendants" in canton
    article = "\n".join(tables["defendants_article"]["warnings"])
    assert "Never sum across offence codes" in article
    assert "2.1 million rows per year" in article
    assert "'B'" in tables["offences"]["columns_hint"]["obs_status"]
    assert "'Q'" in tables["defendants_canton"]["columns_hint"]["obs_status"]
