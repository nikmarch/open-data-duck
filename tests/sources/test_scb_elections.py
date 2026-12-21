from __future__ import annotations

import json
import re
from pathlib import Path

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "scb.elections"
NAMESPACE = "odd.scb_elections.latest"
BASE_URL = (
    "https://statistikdatabasen.scb.se/api/v2/tables/{table}/data"
    "?lang=en&outputFormat=csv&outputFormatParams=UseCodes&"
)
TABLES = {
    "riksdag_results": {
        "pxweb_table": "TAB2706",
        "query": (
            "valueCodes%5BRegion%5D=%2A&valueCodes%5BPartimm%5D=%2A&valueCodes%5BContentsCode%5D=%2A"
            "&valueCodes%5BTid%5D=%2A&stub=Region,Partimm,Tid&heading=ContentsCode"
        ),
        "columns": {
            "Region": "VARCHAR",
            "Partimm": "VARCHAR",
            "Tid": "VARCHAR",
            "ME0104B6": "BIGINT",
            "ME0104B7": "DOUBLE",
        },
        "where": "Region IN ('VR00', '0180') AND Tid IN ('2022', '2026') AND Partimm IN ('S', 'M', 'SD')",
        "order_by": ["Region", "Tid", "Partimm"],
        "limit": 12,
        # 291 municipalities + 32 constituency codes x 11 party codes x 2 measures x 16 elections.
        "cells": 323 * 11 * 2 * 16,
    },
    "municipal_council_results": {
        "pxweb_table": "TAB2685",
        "query": (
            "valueCodes%5BRegion%5D=%2A&valueCodes%5BPartimm%5D=%2A&valueCodes%5BContentsCode%5D=%2A"
            "&valueCodes%5BTid%5D=%2A&stub=Region,Partimm,Tid&heading=ContentsCode"
        ),
        "columns": {
            "Region": "VARCHAR",
            "Partimm": "VARCHAR",
            "Tid": "VARCHAR",
            "ME0104B1": "BIGINT",
            "ME0104B2": "DOUBLE",
        },
        "where": "Region IN ('00', '0180') AND Tid IN ('2022', '2026') AND Partimm IN ('S', 'M', 'SD')",
        "order_by": ["Region", "Tid", "Partimm"],
        "limit": 12,
        # Sweden + 291 municipalities x 11 party codes x 2 measures x 16 elections.
        "cells": 292 * 11 * 2 * 16,
    },
    "riksdag_seats": {
        "pxweb_table": "TAB3532",
        "query": (
            "valueCodes%5BRegion%5D=%2A&valueCodes%5BParti%5D=%2A&valueCodes%5BContentsCode%5D=%2A"
            "&valueCodes%5BTid%5D=%2A&stub=Region,Parti,Tid&heading=ContentsCode"
        ),
        "columns": {
            "Region": "VARCHAR",
            "Parti": "VARCHAR",
            "Tid": "VARCHAR",
            "ME0104C3": "BIGINT",
        },
        "where": "Region = 'VR00' AND Tid IN ('2022', '2026')",
        "order_by": ["Tid", "Parti"],
        "limit": 18,
        # Sweden + 31 constituency codes x 9 parties x 1 measure x 16 elections.
        "cells": 32 * 9 * 1 * 16,
    },
    "voting_rates": {
        "pxweb_table": "TAB2707",
        "query": (
            "valueCodes%5BRegion%5D=%2A&valueCodes%5BContentsCode%5D=%2A"
            "&valueCodes%5BTid%5D=%2A&stub=Region,Tid&heading=ContentsCode"
        ),
        "columns": {
            "Region": "VARCHAR",
            "Tid": "VARCHAR",
            "ME0104B8": "DOUBLE",
            "ME0104C5": "DOUBLE",
            "ME0104C6": "DOUBLE",
        },
        "where": "Region IN ('00', '0180', '1280', '1480') AND Tid IN ('2018', '2022', '2026')",
        "order_by": ["Region", "Tid"],
        "limit": 12,
        # Sweden + 291 municipalities x 3 tiers x 16 elections.
        "cells": 292 * 3 * 16,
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


def test_scb_elections_is_a_cc0_pxwebapi_csv_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["license_url"] == "https://creativecommons.org/publicdomain/zero/1.0/"
    assert "Statistics Sweden" in source["authority"] and "Valmyndigheten" in source["authority"]
    assert "TAB2706 / TAB2685 / TAB3532 / TAB2707" in source["attribution"] and "CC0" in source["attribution"]
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["release"]["latest"]["method"] == "static-pxwebapi-v2-csv-query"
    assert source["release"]["latest"]["url"] == _url("riksdag_results")
    assert source["discovery"]["namespace"] == NAMESPACE
    assert [table["id"] for table in source["tables"]] == list(TABLES)


def test_scb_elections_urls_are_percent_encoded_and_under_cell_limit() -> None:
    for table_id, expected in TABLES.items():
        url = _url(table_id)
        # A literal * makes DuckDB treat the HTTP URL as a glob; brackets must stay encoded too.
        assert "*" not in url
        assert "[" not in url and "]" not in url
        assert "statistikdatabasen.scb.se/api/v2/tables/" in url
        assert "outputFormat=csv" in url and "outputFormatParams=UseCodes" in url
        # Every election table fits in one full-wildcard GET, so no top()/from() windows are needed.
        assert "top(" not in url and "from(" not in url
        assert expected["cells"] < PXWEB_MAX_DATA_CELLS, table_id
    # The seats table names its party dimension Parti, the two vote tables Partimm, turnout has none.
    assert "valueCodes%5BParti%5D=%2A" in _url("riksdag_seats")
    assert "valueCodes%5BPartimm%5D=%2A" in _url("riksdag_results")
    assert "valueCodes%5BPartimm%5D=%2A" in _url("municipal_council_results")
    assert "Parti" not in _url("voting_rates")


def test_scb_elections_discover_sql_pins_every_column_type_and_latin1() -> None:
    source = _source()
    rows = _discover_rows(source["discovery"]["discover_sql"])
    assert list(rows) == list(TABLES)
    for table_id, expected in TABLES.items():
        assert rows[table_id]["reader"] == "read_csv"
        assert rows[table_id]["path"] == _url(table_id)
        # SCB serves these CSVs as iso-8859-1 and the party code ÖVRIGA has a non-ASCII byte,
        # so the facade must bind encoding = 'latin-1' (same safe reader option census.popest uses).
        assert rows[table_id]["reader_options"] == {
            "header": True,
            "nullstr": "..",
            "encoding": "latin-1",
            "columns": expected["columns"],
        }
        # Dimension codes stay VARCHAR so years and 4-digit municipality codes keep their form.
        for column in ("Region", "Partimm", "Parti", "Tid"):
            if column in expected["columns"]:
                assert expected["columns"][column] == "VARCHAR", (table_id, column)
    # Counts are integers, shares and turnout percentages are doubles.
    for table_id, column in (("riksdag_results", "ME0104B6"), ("municipal_council_results", "ME0104B1"), ("riksdag_seats", "ME0104C3")):
        assert TABLES[table_id]["columns"][column] == "BIGINT"
    for table_id, column in (("riksdag_results", "ME0104B7"), ("municipal_council_results", "ME0104B2")):
        assert TABLES[table_id]["columns"][column] == "DOUBLE"
    assert all(kind == "DOUBLE" for name, kind in TABLES["voting_rates"]["columns"].items() if name.startswith("ME0104"))


def test_scb_elections_tables_have_matching_validation_pairs() -> None:
    source = _source()
    for table in source["tables"]:
        expected = TABLES[table["id"]]
        assert table["ref"] == f"{NAMESPACE}.{table['id']}"
        assert table["ask_for"]
        assert set(table["columns_hint"]) == set(expected["columns"])
        assert any("Smoke sample on 2026-12-20" in warning for warning in table["warnings"])
        assert any("percent-encoded" in warning for warning in table["warnings"])
        assert any("HEAD with 405" in warning for warning in table["warnings"])
        assert any("nullstr" in warning for warning in table["warnings"])
        assert any("encoding = 'latin-1'" in warning for warning in table["warnings"])
        assert any("revised in place" in warning for warning in table["warnings"])
        assert any("150,000 data cells" in warning for warning in table["warnings"])

        (validation,) = table["validations"]
        assert validation["id"] == table["ref"]
        assert validation["release"] == "latest"
        assert validation["source_release_floats"] is True
        assert validation["compare"] == "exact"
        assert validation["order_by"] == expected["order_by"]
        assert validation["limit"] == expected["limit"]
        assert f"'{_url(table['id'])}'" in validation["direct_sql"]
        assert "nullstr = '..'" in validation["direct_sql"]
        assert "encoding = 'latin-1'" in validation["direct_sql"]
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


def test_scb_elections_warns_about_totals_codes_and_boundaries() -> None:
    tables = {table["id"]: table for table in _source()["tables"]}
    # The Sweden total code differs between tables: VR00 in the Riksdag tables, 00 elsewhere.
    assert any("VR00" in warning and "not 00" in warning for warning in tables["riksdag_results"]["warnings"])
    assert any("Region LIKE 'VR%'" in warning for warning in tables["riksdag_results"]["warnings"])
    assert any("00 here but VR00" in warning for warning in tables["municipal_council_results"]["warnings"])
    assert any("VR00 is already the Sweden total" in warning and "349" in warning for warning in tables["riksdag_seats"]["warnings"])
    assert any("00 is already the Sweden total" in warning for warning in tables["voting_rates"]["warnings"])
    for table_id in ("riksdag_results", "municipal_council_results"):
        hint = tables[table_id]["columns_hint"]["Partimm"]
        for code in ("ÖVRIGA", "OGILTIGA", "VALSKOLKARE", "FP"):
            assert code in hint, (table_id, code)
        assert any("share of valid votes" in warning for warning in tables[table_id]["warnings"])
    assert any("redrawn in 1994 and 1998" in warning for warning in tables["riksdag_results"]["warnings"])
    assert any("redrawn in 1994 and 1998" in warning for warning in tables["riksdag_seats"]["warnings"])
    assert any("Local parties" in warning and "ÖVRIGA" in warning for warning in tables["municipal_council_results"]["warnings"])
    assert any("ME0104B1/B2" in warning and "ME0104B6/B7" in warning for warning in tables["municipal_council_results"]["warnings"])
    assert any("NYD" in warning and "1991" in warning for warning in tables["riksdag_seats"]["warnings"])
    assert any("Zero and NULL mean different things" in warning for warning in tables["riksdag_seats"]["warnings"])
    assert "NYD" in tables["riksdag_seats"]["columns_hint"]["Parti"]
    assert "Fyrstad" in tables["riksdag_seats"]["columns_hint"]["Region"]
    assert any("Gotland (0980)" in warning for warning in tables["voting_rates"]["warnings"])
    assert any("denominators differ" in warning for warning in tables["voting_rates"]["warnings"])
    assert "Riksdag" in tables["voting_rates"]["columns_hint"]["ME0104B8"]
    assert "county" in tables["voting_rates"]["columns_hint"]["ME0104C5"]
    assert "municipal council" in tables["voting_rates"]["columns_hint"]["ME0104C6"]


def test_scb_elections_discover_sql_passes_native_source_sql_guard() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]
    assert ";" not in discover_sql
    tokens = set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower()))
    assert not tokens & BLOCKED_SOURCE_SQL_TOKENS
    assert discover_sql.count("AS reader_options") == len(TABLES)
