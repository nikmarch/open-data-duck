from __future__ import annotations

import json
import re
from pathlib import Path

import duckdb

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "abs.data-api.merch"
NAMESPACE = "odd.abs.latest"
TABLES = {
    "merch_exp": ("MERCH_EXP", "COUNTRY_DEST", "STATE_ORIGIN"),
    "merch_imp": ("MERCH_IMP", "COUNTRY_ORIGIN", "STATE_DEST"),
}
BLOCKED_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
    "getvariable", "current_setting", "duckdb_settings", "duckdb_secrets",
}


def _url(dataflow: str) -> str:
    return (
        f"https://data.api.abs.gov.au/rest/data/ABS,{dataflow},1.1.0/TOT..TOT.M"
        "?startPeriod=2024-01&format=csvfile"
    )


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def test_abs_merch_is_a_cc_by_sdmx_csv_source_in_abs_namespace() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["license_url"] == "https://www.abs.gov.au/website-privacy-copyright-and-disclaimer"
    assert "CC BY 4.0" in source["attribution"]
    assert source["discovery"]["namespace"] == NAMESPACE
    assert [table["id"] for table in source["tables"]] == list(TABLES)
    for legacy_field in ("duckdb", "description", "homepage", "ai", "tags", "topics"):
        assert legacy_field not in source


def test_abs_merch_validation_pairs_use_keyed_urls_and_facades() -> None:
    for table in _source()["tables"]:
        dataflow, country, state = TABLES[table["id"]]
        [validation] = table["validations"]
        assert table["ref"] == f"{NAMESPACE}.{table['id']}"
        assert validation["id"] == table["ref"]
        assert validation["compare"] == "exact"
        assert validation["order_by"] == [country, "TIME_PERIOD"]
        assert validation["limit"] == 6
        assert f"read_csv_auto('{_url(dataflow)}', header = true)" in validation["direct_sql"]
        assert f"FROM {table['ref']}" in validation["odd_sql"]
        for sql in (validation["direct_sql"], validation["odd_sql"]):
            assert f"COMMODITY_SITC, {country}, {state}, FREQ, TIME_PERIOD, OBS_VALUE" in sql
            assert "TIME_PERIOD BETWEEN '2024-01' AND '2024-02'" in sql
            assert f"ORDER BY {country}, TIME_PERIOD" in sql
        for column in ("COMMODITY_SITC", country, state, "TIME_PERIOD", "OBS_VALUE", "UNIT_MULT"):
            assert column in table["columns_hint"]
        warnings = "\n".join(table["warnings"]).casefold()
        assert "double counts" in warnings
        assert "thousands of aud" in warnings


def test_abs_merch_discovery_rows_and_reader_options() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]
    rows = duckdb.connect().execute(discover_sql.rstrip().rstrip(";")).fetchall()
    assert [(name, reader, path) for name, reader, path, _, _ in rows] == [
        (name, "read_csv_auto", _url(dataflow)) for name, (dataflow, _, _) in TABLES.items()
    ]
    for _, _, _, layer, options in rows:
        assert layer is None
        assert json.loads(options) == {"header": True}


def test_abs_merch_discover_sql_avoids_blocked_tokens() -> None:
    tokens = set(re.findall(r"[A-Za-z0-9_]+", _source()["discovery"]["discover_sql"].lower()))
    assert not tokens & BLOCKED_TOKENS
