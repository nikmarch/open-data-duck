from __future__ import annotations

import json
import re
from pathlib import Path

import duckdb

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "cepii.baci"
NAMESPACE = "odd.cepii_baci.latest"
ARCHIVE = "zip://https://www.cepii.fr/DATA_DOWNLOAD/baci/data/BACI_HS22_V202601.zip/"
MEMBERS = {
    "trade_flows": "BACI_HS22_Y2024_V202601.csv",
    "country_codes": "country_codes_V202601.csv",
    "product_codes": "product_codes_HS22_V202601.csv",
}
COLUMNS = {
    "trade_flows": {"t": "INTEGER", "i": "INTEGER", "j": "INTEGER", "k": "VARCHAR", "v": "DOUBLE", "q": "DOUBLE"},
    "country_codes": {
        "country_code": "INTEGER",
        "country_name": "VARCHAR",
        "country_iso2": "VARCHAR",
        "country_iso3": "VARCHAR",
    },
    "product_codes": {"code": "VARCHAR", "description": "VARCHAR"},
}
BLOCKED_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
    "getvariable", "current_setting", "duckdb_settings", "duckdb_secrets",
}


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _discovery_rows() -> list[tuple]:
    discover_sql = _source()["discovery"]["discover_sql"]
    return duckdb.connect().execute(discover_sql.rstrip().rstrip(";")).fetchall()


def test_cepii_baci_is_a_pinned_v202601_zipfs_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["requirements"] == {"duckdb_extensions": [{"name": "zipfs", "repository": "community"}]}
    assert source["license_url"] == "https://www.etalab.gouv.fr/wp-content/uploads/2018/11/open-licence.pdf"
    assert "Etalab Open Licence 2.0" in source["attribution"]
    assert "version 202601" in source["attribution"]
    assert "Gaulier" in source["attribution"]
    assert source["release"]["latest"]["url"] == "https://www.cepii.fr/DATA_DOWNLOAD/baci/data/BACI_HS22_V202601.zip"
    assert source["discovery"]["namespace"] == NAMESPACE
    assert [table["id"] for table in source["tables"]] == list(MEMBERS)
    for legacy_field in ("duckdb", "description", "homepage", "ai", "tags", "topics"):
        assert legacy_field not in source


def test_cepii_baci_validation_pairs_read_the_same_zip_member_as_the_facade() -> None:
    for table in _source()["tables"]:
        assert table["ref"] == f"{NAMESPACE}.{table['id']}"
        [validation] = table["validations"]
        assert validation["id"] == table["ref"]
        assert validation["release"] == "latest"
        assert validation["source_release"] == "V202601"
        assert validation["compare"] == "exact"
        assert validation["limit"] == 5
        assert f"'{ARCHIVE}{MEMBERS[table['id']]}'" in validation["direct_sql"]
        assert "INSTALL zipfs FROM community" in validation["direct_sql"]
        assert f"FROM {table['ref']}" in validation["odd_sql"]
        assert "read_csv" not in validation["odd_sql"]
        assert "zipfs" not in validation["odd_sql"]
        for column, column_type in COLUMNS[table["id"]].items():
            assert f"'{column}': '{column_type}'" in validation["direct_sql"]


def test_cepii_baci_discovery_rows_are_safe_and_typed() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]

    tokens = set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower()))
    assert not tokens & BLOCKED_TOKENS
    assert discover_sql.count(";") == 1

    rows = _discovery_rows()
    assert [row[0] for row in rows] == list(MEMBERS)
    for name, reader, path, layer, reader_options in rows:
        assert (reader, path, layer) == ("read_csv", f"{ARCHIVE}{MEMBERS[name]}", None)
        options = json.loads(reader_options)
        assert options["header"] is True
        assert options["columns"] == COLUMNS[name]
        if name in ("country_codes", "product_codes"):
            # Names/descriptions use RFC 4180 doubled quotes; the sniffer misses the escape.
            assert (options["quote"], options["escape"]) == ('"', '"')
        else:
            assert "escape" not in options


def test_cepii_baci_hs_codes_stay_varchar_and_columns_hint_matches_reader() -> None:
    source = _source()
    columns_by_table = {row[0]: list(json.loads(row[4])["columns"]) for row in _discovery_rows()}

    for table in source["tables"]:
        assert list(table["columns_hint"]) == columns_by_table[table["id"]]

    trade_flows = source["tables"][0]
    warnings = "\n".join(trade_flows["warnings"]).casefold()
    assert "thousands of usd" in warnings
    assert "concordance" in warnings
    assert "not iso3" in warnings
    assert "leading zero" in trade_flows["columns_hint"]["k"]
