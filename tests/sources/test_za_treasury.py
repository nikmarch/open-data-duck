from __future__ import annotations

import re
from pathlib import Path

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "za_treasury.municipal-money"
NAMESPACE = "odd.za_treasury.latest"
API = "https://municipaldata.treasury.gov.za/api/cubes"
INCEXP_URL = (
    f"{API}/incexp_v2/facts?cut=financial_year_end.year%3A2023%7Cdemarcation.code%3A%22CPT%22"
    "%7Camount_type.code%3A%22AUDA%22&pagesize=20000"
)
MUNICIPALITIES_URL = f"{API}/municipalities/facts?pagesize=1000"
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


def test_za_treasury_is_an_attribution_json_api_source_in_its_own_namespace() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["license_url"] == "https://municipaldata.treasury.gov.za/terms"
    assert "National Treasury" in source["attribution"]
    assert "municipaldata.treasury.gov.za" in source["attribution"]
    assert source["discovery"]["namespace"] == NAMESPACE
    assert set(_tables()) == {"municipal_incexp_facts", "municipalities"}
    for legacy_field in ("duckdb", "description", "homepage", "ai", "tags", "topics"):
        assert legacy_field not in source


def test_za_treasury_validation_pairs_read_the_same_api_cuts() -> None:
    tables = _tables()
    for table_id, url in (("municipal_incexp_facts", INCEXP_URL), ("municipalities", MUNICIPALITIES_URL)):
        table = tables[table_id]
        [validation] = table["validations"]
        assert table["ref"] == f"{NAMESPACE}.{table_id}"
        assert validation["id"] == table["ref"]
        assert validation["compare"] == "exact"
        assert f"FROM {table['ref']}" in validation["odd_sql"]
        assert f"read_json_auto('{url}')" in validation["direct_sql"]
        assert "unnest(data) AS t(f)" in validation["direct_sql"]

    incexp = tables["municipal_incexp_facts"]["validations"][0]
    for sql in (incexp["direct_sql"], incexp["odd_sql"]):
        assert "IN ('0200', '0300', '0700')" in sql
        assert "ORDER BY item_code" in sql


def test_za_treasury_hints_are_snake_case_and_warnings_name_caveats() -> None:
    tables = _tables()
    for table in tables.values():
        assert all(re.fullmatch(r"[a-z0-9_]+", key) for key in table["columns_hint"])
    for column in ("demarcation_code", "item_code", "function_code", "financial_year_end", "amount_type_code", "amount"):
        assert column in tables["municipal_incexp_facts"]["columns_hint"]
    for column in ("demarcation_code", "name", "category", "province_code", "parent_code", "miif_category"):
        assert column in tables["municipalities"]["columns_hint"]
    warnings = "\n".join(tables["municipal_incexp_facts"]["warnings"])
    for caveat in ("fixed cut", "AUDA", "ACT", "subtotal", "2019/20", "legacy incexp", "URL-encoded", "20000"):
        assert caveat in warnings
    assert "category IN ('A', 'B')" in "\n".join(tables["municipalities"]["warnings"])


def test_za_treasury_discovery_sql_is_safe_and_flattens_dotted_fields() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]
    assert "'municipal_incexp_facts' AS name" in discover_sql
    assert "'municipalities' AS name" in discover_sql
    assert discover_sql.count("'sql' AS reader") == 2
    assert f"read_json_auto(''{INCEXP_URL}'')" in discover_sql
    assert f"read_json_auto(''{MUNICIPALITIES_URL}'')" in discover_sql
    assert 'f."demarcation.code" AS demarcation_code' in discover_sql
    assert 'f."municipality.demarcation_code" AS demarcation_code' in discover_sql
    assert ";" not in discover_sql
    tokens = set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower()))
    assert not tokens & BLOCKED_SOURCE_SQL_TOKENS
