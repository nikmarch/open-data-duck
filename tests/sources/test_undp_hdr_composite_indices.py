from __future__ import annotations

import json
import re
from pathlib import Path

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "undp.hdr.composite-indices"
NAMESPACE = "odd.undp.latest"
CSV_URL = "https://hdr.undp.org/sites/default/files/2025_HDR/HDR25_Composite_indices_complete_time_series.csv"
SINGLE_YEAR_COLUMNS = "hdicode, region, hdi_rank_2023, gdi_group_2023, gii_rank_2023, rankdiff_hdi_phdi_2023"
BLOCKED_SQL_TOKENS = {
    "alter", "attach", "call", "checkpoint", "copy", "create", "delete", "detach", "drop",
    "export", "import", "insert", "install", "load", "pragma", "reset", "set", "update", "vacuum",
}


def _load_source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _tables() -> dict[str, dict]:
    return {table["id"]: table for table in _load_source()["tables"]}


def test_undp_hdr_declares_wide_and_long_facades() -> None:
    source = _load_source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["categories"][0] == "economy-labor"
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["license_url"] == "https://hdr.undp.org/copyright-and-terms-use"
    for text in ("Human Development Report 2025", "Creative Commons Attribution 3.0 IGO", "not comparable across reports"):
        assert text in source["attribution"]
    assert source["release"]["latest"] == {"method": "static-url", "url": CSV_URL}
    assert source["discovery"]["namespace"] == NAMESPACE
    tables = _tables()
    assert list(tables) == ["composite_indices", "indicator_values"]
    for table_id, table in tables.items():
        assert table["ref"] == f"{NAMESPACE}.{table_id}"
        assert table["rows_basis"] == "full"
    assert tables["composite_indices"]["rows_estimate"] == 206
    assert tables["indicator_values"]["rows_estimate"] == 199299


def test_undp_hdr_validation_pairs_match() -> None:
    for table_id, table in _tables().items():
        assert len(table["validations"]) == 1
        validation = table["validations"][0]
        ref = f"{NAMESPACE}.{table_id}"

        assert validation["id"] == ref
        assert validation["release"] == "latest"
        assert validation["source_release"] == "2025"
        assert validation["compare"] == "exact"
        assert f"FROM {ref}\n" in validation["odd_sql"]
        assert "httpfs" not in validation["odd_sql"]
        assert f"read_csv('{CSV_URL}',\n" in validation["direct_sql"]
        assert "encoding = 'latin-1'" in validation["direct_sql"]
        order = ", ".join(validation["order_by"])
        tail = f"ORDER BY {order}\nLIMIT {validation['limit']};"
        assert validation["direct_sql"].rstrip().endswith(tail)
        assert validation["odd_sql"].rstrip().endswith(tail)

        def _final_select(sql: str) -> str:
            last = sql.rindex("SELECT")
            return sql[last : sql.index("FROM", last)]

        assert _final_select(validation["direct_sql"]) == _final_select(validation["odd_sql"])

        def _where(sql: str) -> str:
            return sql[sql.rindex("WHERE") : sql.rindex("ORDER BY")]

        assert _where(validation["direct_sql"]) == _where(validation["odd_sql"])


def test_undp_hdr_discovery_binds_latin1_and_unpivot() -> None:
    discover_sql = _load_source()["discovery"]["discover_sql"]

    assert discover_sql.count(";") == 1
    assert discover_sql.count("UNION ALL") == 1
    assert "'composite_indices' AS name,\n       'read_csv' AS reader" in discover_sql
    assert f"'{CSV_URL}' AS path" in discover_sql
    options = [json.loads(m) for m in re.findall(r"'(\{.*\})' AS reader_options", discover_sql)]
    assert options == [{"header": True, "encoding": "latin-1"}]
    assert "'indicator_values' AS name,\n       'sql' AS reader" in discover_sql
    assert f"read_csv(''{CSV_URL}'', header = true, encoding = ''latin-1'')" in discover_sql
    assert f"SELECT * EXCLUDE ({SINGLE_YEAR_COLUMNS})" in discover_sql
    assert "ON COLUMNS(* EXCLUDE (iso3, country)) INTO NAME k VALUE v" in discover_sql
    assert "regexp_extract(k, ''^(.*)_([0-9]{4})$'', 2) AS INTEGER) AS year" in discover_sql

    long_direct = _tables()["indicator_values"]["validations"][0]["direct_sql"]
    assert f"SELECT * EXCLUDE ({SINGLE_YEAR_COLUMNS})" in long_direct
    assert "ON COLUMNS(* EXCLUDE (iso3, country)) INTO NAME k VALUE v" in long_direct


def test_undp_hdr_discover_sql_avoids_blocked_tokens() -> None:
    """The native source-SQL validator tokenizes on non-alphanumerics without
    respecting string literals."""
    discover_sql = _load_source()["discovery"]["discover_sql"]
    tokens = set(re.findall(r"[A-Za-z0-9]+", discover_sql.lower()))
    assert not tokens & BLOCKED_SQL_TOKENS


def test_undp_hdr_columns_hint_and_warnings() -> None:
    tables = _tables()
    assert list(tables["indicator_values"]["columns_hint"]) == ["iso3", "country", "indicator", "year", "value"]
    wide_hint = tables["composite_indices"]["columns_hint"]
    for column in ("iso3", "country", "hdicode", "region", "hdi_rank_2023", "hdi_2023", "gii_2023", "ihdi_2023", "phdi_2023"):
        assert column in wide_hint
    # columns_hint keys are literal column names checked by the canary.
    assert all(re.fullmatch(r"[a-z0-9_]+", key) for table in tables.values() for key in table["columns_hint"])

    for table in tables.values():
        for item in [*table["ask_for"], *table["warnings"]]:
            assert isinstance(item, str)
            assert len(item) > 20
        warnings = "\n".join(table["warnings"])
        assert "ZZ%" in warnings
        assert "not comparable" in warnings
        assert "Smoke sample:" in warnings
    assert "encoding = 'latin-1'" in "\n".join(tables["composite_indices"]["warnings"])


def test_undp_namespace_is_unique() -> None:
    registry = load_registry(REGISTRY_PATH)
    namespaces = [
        source["id"]
        for source in registry["sources"]
        if source.get("discovery", {}).get("namespace") == NAMESPACE
    ]
    assert namespaces == [SOURCE_ID]
