from __future__ import annotations

import json
import re
from pathlib import Path

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "scb.trade"
NAMESPACE = "odd.scb_trade.latest"
BASE_URL = (
    "https://statistikdatabasen.scb.se/api/v2/tables/{table}/data"
    "?lang=en&outputFormat=csv&outputFormatParams=UseCodes&"
)
TABLES = {
    "partner_annual": {
        "pxweb_table": "TAB3195",
        "query": (
            "valueCodes%5BHandelspartner%5D=%2A&valueCodes%5BContentsCode%5D=%2A"
            "&valueCodes%5BTid%5D=%2A&stub=Handelspartner,Tid&heading=ContentsCode"
        ),
        "columns": {
            "Handelspartner": "VARCHAR",
            "Tid": "VARCHAR",
            "HA0201J8": "BIGINT",
            "HA0201J9": "BIGINT",
        },
        "where": "Handelspartner IN ('TOT', 'DE', 'NO', 'US', 'CN') AND Tid IN ('2000', '2025')",
        "order_by": ["Handelspartner", "Tid"],
        "limit": 10,
        # 263 partners x 2 measures x 28 years.
        "cells": 263 * 2 * 28,
    },
    "partner_monthly": {
        "pxweb_table": "TAB3196",
        "query": (
            "valueCodes%5BHandelspartner%5D=%2A&valueCodes%5BContentsCode%5D=%2A"
            "&valueCodes%5BTid%5D=top(280)&stub=Handelspartner,Tid&heading=ContentsCode"
        ),
        "columns": {
            "Handelspartner": "VARCHAR",
            "Tid": "VARCHAR",
            "HA0201G7": "BIGINT",
            "HA0201G8": "BIGINT",
        },
        "where": "Handelspartner IN ('TOT', 'NO') AND Tid IN ('2025M01', '2025M06')",
        "order_by": ["Handelspartner", "Tid"],
        "limit": 4,
        # 263 partners x 2 measures x rolling 280 months.
        "cells": 263 * 2 * 280,
    },
    "sitc1_partner_annual": {
        "pxweb_table": "TAB3197",
        "query": (
            "valueCodes%5BHandelspartner%5D=%2A&codelist%5BVarugruppSITCrev3%5D=vs_VarugruppSITCrev3A"
            "&valueCodes%5BVarugruppSITCrev3%5D=%2A&valueCodes%5BContentsCode%5D=HA0201CE,HA0201CG"
            "&valueCodes%5BTid%5D=from(2000)&stub=Handelspartner,VarugruppSITCrev3,Tid&heading=ContentsCode"
        ),
        "columns": {
            "Handelspartner": "VARCHAR",
            "VarugruppSITCrev3": "VARCHAR",
            "Tid": "VARCHAR",
            "HA0201CE": "BIGINT",
            "HA0201CG": "BIGINT",
        },
        "where": "Handelspartner IN ('DE', 'US') AND VarugruppSITCrev3 IN ('5', '7') AND Tid = '2025'",
        "order_by": ["Handelspartner", "VarugruppSITCrev3"],
        "limit": 4,
        # 263 partners x 10 sections x 2 value measures x 26 years (2000-2025).
        "cells": 263 * 10 * 2 * 26,
    },
    "sitc2_total_monthly": {
        "pxweb_table": "TAB3198",
        "query": (
            "valueCodes%5BHandelspartner%5D=TOT&codelist%5BVarugruppSITCrev3%5D=vs_VarugruppSITCrev3B"
            "&valueCodes%5BVarugruppSITCrev3%5D=%2A&valueCodes%5BContentsCode%5D=%2A"
            "&valueCodes%5BTid%5D=%2A&stub=Handelspartner,VarugruppSITCrev3,Tid&heading=ContentsCode"
        ),
        "columns": {
            "Handelspartner": "VARCHAR",
            "VarugruppSITCrev3": "VARCHAR",
            "Tid": "VARCHAR",
            "HA0201CI": "BIGINT",
            "HA0201CJ": "BIGINT",
            "HA0201CK": "BIGINT",
            "HA0201CL": "BIGINT",
        },
        "where": "VarugruppSITCrev3 IN ('54', '78') AND Tid IN ('2025M01', '2025M06')",
        "order_by": ["VarugruppSITCrev3", "Tid"],
        "limit": 4,
        # 1 partner x 66 divisions x 4 measures x 381 months (1995M01-2026M09).
        "cells": 1 * 66 * 4 * 381,
    },
}
PXWEB_MAX_DATA_CELLS = 150_000
BLOCKED_SOURCE_SQL_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
    "getvariable", "current_setting", "duckdb_settings", "duckdb_secrets",
}


def _url(table_id: str) -> str:
    expected = TABLES[table_id]
    return BASE_URL.format(table=expected["pxweb_table"]) + expected["query"]


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _discover_rows(discover_sql: str) -> dict[str, dict]:
    rows = {}
    for block in discover_sql.split("UNION ALL"):
        name = re.search(r"'([a-z0-9_]+)' AS name", block)
        reader = re.search(r"'([a-z_]+)' AS reader", block)
        path = re.search(r"'(https://[^']+)' AS path", block)
        reader_options = re.search(r"'(\{.*\})' AS reader_options", block, re.S)
        assert name and reader and path and reader_options, block
        rows[name.group(1)] = {
            "reader": reader.group(1),
            "path": path.group(1),
            "reader_options": json.loads(reader_options.group(1)),
        }
    return rows


def test_scb_trade_is_a_cc0_pxwebapi_csv_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["license_url"] == "https://creativecommons.org/publicdomain/zero/1.0/"
    assert "Statistics Sweden" in source["authority"]
    assert "TAB3195 / TAB3196 / TAB3197 / TAB3198" in source["attribution"] and "CC0" in source["attribution"]
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["release"]["latest"]["method"] == "static-pxwebapi-v2-csv-query"
    assert source["release"]["latest"]["url"] == _url("partner_annual")
    assert source["discovery"]["namespace"] == NAMESPACE
    assert [table["id"] for table in source["tables"]] == list(TABLES)


def test_scb_trade_urls_are_percent_encoded_and_under_cell_limit() -> None:
    for table_id, expected in TABLES.items():
        url = _url(table_id)
        # A literal * makes DuckDB treat the HTTP URL as a glob; brackets must stay encoded too.
        assert "*" not in url
        assert "[" not in url and "]" not in url
        assert "statistikdatabasen.scb.se/api/v2/tables/" in url
        assert "outputFormat=csv" in url and "outputFormatParams=UseCodes" in url
        assert expected["cells"] < PXWEB_MAX_DATA_CELLS, table_id
    # The two trimmed tables rely on PxWeb selection expressions instead of a full wildcard.
    assert "valueCodes%5BTid%5D=top(280)" in _url("partner_monthly")
    assert "valueCodes%5BTid%5D=from(2000)" in _url("sitc1_partner_annual")
    assert "codelist%5BVarugruppSITCrev3%5D=vs_VarugruppSITCrev3A" in _url("sitc1_partner_annual")
    assert "codelist%5BVarugruppSITCrev3%5D=vs_VarugruppSITCrev3B" in _url("sitc2_total_monthly")
    assert "valueCodes%5BHandelspartner%5D=TOT" in _url("sitc2_total_monthly")
    # The full monthly and full annual SITC tables would blow the limit, which is why they are trimmed.
    assert 263 * 2 * 345 > PXWEB_MAX_DATA_CELLS
    assert 263 * 10 * 2 * 31 > PXWEB_MAX_DATA_CELLS


def test_scb_trade_discover_sql_pins_every_column_type() -> None:
    source = _source()
    rows = _discover_rows(source["discovery"]["discover_sql"])
    assert list(rows) == list(TABLES)
    for table_id, expected in TABLES.items():
        assert rows[table_id]["reader"] == "read_csv"
        assert rows[table_id]["path"] == _url(table_id)
        assert rows[table_id]["reader_options"] == {
            "header": True,
            "nullstr": "..",
            "columns": expected["columns"],
        }
        # Dimension codes stay VARCHAR so '2025M06', SITC '00'-'09' and years are not sniffed as BIGINT.
        for column in ("Handelspartner", "Tid", "VarugruppSITCrev3"):
            if column in expected["columns"]:
                assert expected["columns"][column] == "VARCHAR", (table_id, column)
        for column, column_type in expected["columns"].items():
            if column.startswith("HA0201"):
                assert column_type == "BIGINT", (table_id, column)


def test_scb_trade_tables_have_matching_validation_pairs() -> None:
    source = _source()
    for table in source["tables"]:
        expected = TABLES[table["id"]]
        assert table["ref"] == f"{NAMESPACE}.{table['id']}"
        assert table["ask_for"]
        assert set(table["columns_hint"]) == set(expected["columns"])
        assert any("Smoke sample on 2026-12-18" in warning for warning in table["warnings"])
        assert any("percent-encoded" in warning for warning in table["warnings"])
        assert any("HEAD with 405" in warning for warning in table["warnings"])
        assert any("nullstr" in warning for warning in table["warnings"])
        assert any("nominal SEK thousand" in warning for warning in table["warnings"])
        assert any("revised in place" in warning for warning in table["warnings"])

        (validation,) = table["validations"]
        assert validation["id"] == table["ref"]
        assert validation["release"] == "latest"
        assert validation["source_release_floats"] is True
        assert validation["compare"] == "exact"
        assert validation["order_by"] == expected["order_by"]
        assert validation["limit"] == expected["limit"]
        assert f"'{_url(table['id'])}'" in validation["direct_sql"]
        assert "nullstr = '..'" in validation["direct_sql"]
        columns_literal = ", ".join(f"'{name}': '{kind}'" for name, kind in expected["columns"].items())
        assert f"columns = {{{columns_literal}}}" in validation["direct_sql"]
        assert f"FROM {table['ref']}" in validation["odd_sql"]
        assert "read_csv" not in validation["odd_sql"]
        select_list = ", ".join(expected["columns"])
        for sql in (validation["direct_sql"], validation["odd_sql"]):
            assert f"SELECT {select_list}" in sql
            assert f"WHERE {expected['where']}" in sql
            assert f"ORDER BY {', '.join(expected['order_by'])}" in sql
            assert f"LIMIT {expected['limit']};" in sql
        assert validation["direct_sql"].split("WHERE", 1)[1] == validation["odd_sql"].split("WHERE", 1)[1]


def test_scb_trade_warns_about_totals_windows_and_adjustment() -> None:
    tables = {table["id"]: table for table in _source()["tables"]}
    for table_id in ("partner_annual", "partner_monthly", "sitc1_partner_annual"):
        assert any("never sum across Handelspartner" in warning for warning in tables[table_id]["warnings"])
        assert "TOT" in tables[table_id]["columns_hint"]["Handelspartner"]
    assert any("Rolling window" in warning and "top(280)" in warning for warning in tables["partner_monthly"]["warnings"])
    assert any("HA0201G7/G8" in warning and "HA0201J8/J9" in warning for warning in tables["partner_monthly"]["warnings"])
    for table_id in ("sitc1_partner_annual", "sitc2_total_monthly"):
        assert any("Not adjusted for non response" in warning for warning in tables[table_id]["warnings"])
        assert any("4,344 codes" in warning for warning in tables[table_id]["warnings"])
    assert any("from(2000)" in warning for warning in tables["sitc1_partner_annual"]["warnings"])
    assert any("HA0201CD and HA0201CF" in warning for warning in tables["sitc1_partner_annual"]["warnings"])
    assert any("World total only" in warning and "=DE" in warning for warning in tables["sitc2_total_monthly"]["warnings"])
    assert any("metric tons are not comparable" in warning for warning in tables["sitc2_total_monthly"]["warnings"])
    assert any("leading zero" in warning for warning in tables["sitc2_total_monthly"]["warnings"])
    assert "metric ton" in tables["sitc2_total_monthly"]["columns_hint"]["HA0201CI"]
    assert "SEK thousand" in tables["sitc2_total_monthly"]["columns_hint"]["HA0201CJ"]
    assert "Belgium and Luxembourg" in tables["partner_annual"]["columns_hint"]["Handelspartner"]


def test_scb_trade_discover_sql_passes_native_source_sql_guard() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]
    assert ";" not in discover_sql
    tokens = set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower()))
    assert not tokens & BLOCKED_SOURCE_SQL_TOKENS
    assert discover_sql.count("AS reader_options") == len(TABLES)
