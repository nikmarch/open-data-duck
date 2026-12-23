from __future__ import annotations

import json
import re
from pathlib import Path

import duckdb

from odd.registry import load_registry
from odd.source_coverage import classify_source, load_plan, source_categories


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "psa.imts"
NAMESPACE = "odd.psa_imts.latest"
BASE_URL = "https://openstat.psa.gov.ph/PXWeb/api/v1/en/DB/2L/IMT/SUM/"
TABLES = {
    "trade_summary_monthly": f"{BASE_URL}0012L4DFTS0.px",
    "trade_by_country_annual": f"{BASE_URL}0012L4DFTS1.px",
}
# Columns the PxWeb v1 JSON response yields for each table: dimension codes
# followed by the measure column named after the PX table title.
COLUMNS = {
    "trade_summary_monthly": [
        "Year", "Month", "Variables",
        "Philippine Total Trade, Imports, Exports, and Balance of Trade in Goods by Month and Year: 1991-2026P",
    ],
    "trade_by_country_annual": ["Country", "Year", "Item", "Philippine Trade by Country 1991-2026"],
}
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


def test_psa_imts_is_a_cc_by_pxweb_v1_post_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["license_url"] == "https://openstat.psa.gov.ph/Terms"
    assert "CC BY 4.0" in source["attribution"]
    assert "Philippine Statistics Authority" in source["authority"]
    assert source["release"]["latest"] == {"method": "static-pxweb-v1-post-query", "url": BASE_URL}
    assert source["discovery"]["namespace"] == NAMESPACE
    assert list(_tables()) == list(TABLES)
    for key in ("description", "homepage", "tags", "topics", "coverage", "cadence", "ai", "duckdb"):
        assert key not in source, key


def test_psa_imts_discovery_rows_are_whole_cube_pxweb_v1_posts() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]
    tokens = set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower()))
    assert not tokens & BLOCKED_TOKENS
    assert ";" not in discover_sql.rstrip().rstrip(";")

    rows = duckdb.connect().execute(discover_sql).fetchall()
    assert [(row[0], row[1], row[2], row[3]) for row in rows] == [
        (name, "open_data_pxweb_v1_post", path, None) for name, path in TABLES.items()
    ]
    for row in rows:
        # The replacement scan passes reader_options["query"] verbatim as the POST body;
        # an empty query array asks PxWeb for every cell of these two small cubes
        # (1,872 and 39,888 cells, both far under the host's limits).
        options = json.loads(row[4])
        assert options == {"query": {"query": []}}
        assert "/api/v1/" in row[2] and row[2].startswith("https://")


def test_psa_imts_tables_have_matching_validation_pairs() -> None:
    for table_id, table in _tables().items():
        ref = f"{NAMESPACE}.{table_id}"
        assert table["ref"] == ref
        assert table["rows_basis"] == "full"
        assert set(table["columns_hint"]) == set(COLUMNS[table_id])
        assert "Year" in table["columns_hint"]

        (validation,) = table["validations"]
        assert validation["id"] == ref
        assert validation["release"] == "latest"
        assert validation["source_release_floats"] is True
        assert validation["compare"] == "exact"

        direct_sql = validation["direct_sql"]
        odd_sql = validation["odd_sql"]
        assert re.search(rf"open_data_pxweb_v1_post\(\s*'{re.escape(TABLES[table_id])}',", direct_sql)
        assert "open_data_pxweb_v1_post" not in odd_sql
        assert odd_sql.startswith("LOAD open_data_duck;\nATTACH ':memory:' AS odd (TYPE open_data_duck);\n")
        assert f"FROM {ref}\n" in odd_sql
        # 2024 (Year code '33') is final, so the pair survives monthly releases.
        assert '"values":["33"]' in direct_sql
        assert "Year = '33'" in odd_sql

        def tail(sql: str) -> str:
            select = sql.index("SELECT")
            return sql[select : sql.index("\nFROM", select)] + sql[sql.index("ORDER BY") :]

        assert tail(direct_sql) == tail(odd_sql)
        body = re.search(r"'(\{\"query\":.*?\})'\s*\)", direct_sql, re.S)
        assert body is not None
        query = json.loads(body.group(1))["query"]
        assert all(item["selection"]["filter"] == "item" for item in query)


def test_psa_imts_warnings_cover_pxweb_code_pitfalls() -> None:
    for table in _tables().values():
        warnings = "\n".join(table["warnings"])
        assert "value codes" in warnings
        assert "1991" in warnings
        assert "CC BY 4.0" in warnings
        for key in ("ask_for", "warnings"):
            assert all(isinstance(item, str) and len(item) > 10 for item in table[key]), (table["id"], key)
        assert all(isinstance(value, str) for value in table["columns_hint"].values())
    summary = "\n".join(_tables()["trade_summary_monthly"]["warnings"])
    assert "Month '12' is the annual total" in summary
    assert "million US dollars" in summary
    assert "Commodity Code" in summary
    country = "\n".join(_tables()["trade_by_country_annual"]["warnings"])
    assert "not match ISO 3166" in country
    assert "carry 0, not NULL" in country


def test_psa_imts_is_classified_as_emerging_national_trade() -> None:
    plan = load_plan(Path("docs/source-coverage.yml"))
    assert classify_source(SOURCE_ID, source_categories(SOURCE_ID), plan.classify) == ("trade", "emerging-national")
