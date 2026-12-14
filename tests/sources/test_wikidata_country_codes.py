from __future__ import annotations

import re
from pathlib import Path

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "wikidata.country_codes"
TABLE_REF = "odd.wikidata.latest.country_codes"
ENDPOINT = "https://query-next.wikidata.org/sparql"
BLOCKED_SOURCE_SQL_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
}


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def test_wikidata_country_codes_is_a_cc0_rdf_community_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["license_url"] == "https://www.wikidata.org/wiki/Wikidata:Licensing"
    assert "CC0" in source["attribution"]
    assert source["requirements"] == {"duckdb_extensions": [{"name": "rdf", "repository": "community"}]}
    assert source["discovery"]["namespace"] == "odd.wikidata.latest"
    assert source["release"]["latest"]["url"] == ENDPOINT
    assert [table["id"] for table in source["tables"]] == ["country_codes"]


def test_wikidata_discovery_pins_one_bounded_sparql_query_on_v2_endpoint() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]

    assert discover_sql.count("'sql' AS reader") == 1
    assert discover_sql.count(";") == 1
    assert f"read_sparql(''{ENDPOINT}''" in discover_sql
    # v1 Blazegraph endpoint is being retired; stay on the v2 (QLever) endpoint.
    assert "query.wikidata.org" not in discover_sql
    assert "wdt:P31 wd:Q6256" in discover_sql
    assert "wdt:P297 ?iso2" in discover_sql
    assert "wdt:P298 ?iso3" in discover_sql
    assert 'wikibase:language "en"' in discover_sql

    # The native source-SQL validator tokenizes on non-alphanumerics, ignoring string literals.
    tokens = set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower()))
    assert not tokens & BLOCKED_SOURCE_SQL_TOKENS


def test_wikidata_validation_pair_uses_fixed_values_list() -> None:
    table = _source()["tables"][0]
    validation = table["validations"][0]

    assert table["ref"] == TABLE_REF
    assert set(table["columns_hint"]) == {"item", "itemLabel", "iso2", "iso3"}
    assert validation["id"] == TABLE_REF
    assert validation["release"] == "latest"
    assert validation["compare"] == "exact"
    assert validation["order_by"] == ["iso3"]
    assert validation["limit"] == 4

    direct_sql = validation["direct_sql"]
    assert "INSTALL rdf FROM community;" in direct_sql
    assert f"read_sparql(\n  '{ENDPOINT}'" in direct_sql
    assert "VALUES ?item { wd:Q265 wd:Q30 wd:Q183 wd:Q17 }" in direct_sql

    odd_sql = validation["odd_sql"]
    assert f"FROM {TABLE_REF}" in odd_sql
    assert "read_sparql" not in odd_sql
    assert "WHERE iso3 IN ('DEU', 'JPN', 'USA', 'UZB')" in odd_sql
    for sql_field in (direct_sql, odd_sql):
        assert "ORDER BY iso3" in sql_field


def test_wikidata_warnings_cover_live_data_varchar_and_ca_bundle() -> None:
    warnings = "\n".join(_source()["tables"][0]["warnings"]).casefold()

    assert "live crowd-edited" in warnings
    assert "varchar" in warnings
    assert "empty strings, not null" in warnings
    assert "60-second timeout" in warnings
    assert "/etc/pki/tls/certs/ca-bundle.crt" in warnings
