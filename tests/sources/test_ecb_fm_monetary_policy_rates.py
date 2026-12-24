from __future__ import annotations

import json
import re
from pathlib import Path

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "ecb.fm.monetary-policy-rates"
NAMESPACE = "odd.ecb_fm.latest"
API = "https://data-api.ecb.europa.eu/service/data"

TABLES = {
    "key_rates": {
        "url": f"{API}/FM/B.U2.EUR.4F.KR.MRR_FR+DFR+MLFR.LEV?format=csvdata",
        "where": "WHERE TIME_PERIOD >= DATE '2026-01-01'",
        "order_by": ["TIME_PERIOD", "KEY"],
        "limit": 9,
        "warning": "ASOF join",
        "smoke": "2.75 / 2.9 / 3.15 from 2026-12-23",
    },
    "estr": {
        "url": f"{API}/EST/B.EU000A2X2A25.WT?format=csvdata",
        "where": "WHERE TIME_PERIOD BETWEEN DATE '2026-12-14' AND DATE '2026-12-18'",
        "order_by": ["TIME_PERIOD"],
        "limit": 5,
        "warning": "no weekend or TARGET2 holiday observations",
        "smoke": "2.443, 2.443, 2.443, 2.443, 2.447",
    },
    "yield_curve": {
        "url": f"{API}/YC/B.U2.EUR.4F.G_N_A.SV_C_YM.SR_3M+SR_1Y+SR_2Y+SR_5Y+SR_10Y+SR_30Y?format=csvdata",
        "where": "WHERE TIME_PERIOD = DATE '2026-12-18'",
        "order_by": ["KEY"],
        "limit": 6,
        "warning": "Always filter DATA_TYPE_FM",
        "smoke": "SR_10Y 3.2354",
    },
}
BLOCKED_SQL_TOKENS = {
    "alter", "attach", "call", "checkpoint", "copy", "create", "delete", "detach", "drop",
    "export", "import", "insert", "install", "load", "pragma", "reset", "set", "update", "vacuum",
}


def _load_source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _tables() -> dict[str, dict]:
    return {table["id"]: table for table in _load_source()["tables"]}


def test_ecb_fm_declares_three_keyless_sdmx_csv_facades() -> None:
    source = _load_source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["categories"] == ["finance-fiscal"]
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["license_url"].startswith(
        "https://www.ecb.europa.eu/stats/ecb_statistics/governance_and_quality_framework/"
    )
    assert "Source: ECB statistics" in source["attribution"]
    for dataset in ("FM", "EST", "YC"):
        assert dataset in source["attribution"]
    assert source["release"]["latest"]["method"] == "static-sdmx-csvdata-api-sample"
    assert source["release"]["latest"]["url"] == TABLES["key_rates"]["url"]
    assert source["discovery"]["namespace"] == NAMESPACE
    tables = _tables()
    assert list(tables) == list(TABLES)
    for table_id, table in tables.items():
        assert table["ref"] == f"{NAMESPACE}.{table_id}"
        assert "format=csvdata" in TABLES[table_id]["url"]


def test_ecb_fm_yield_curve_url_fixes_maturities() -> None:
    url = TABLES["yield_curve"]["url"]
    key = url.split("/YC/")[1].split("?")[0]
    maturities = key.rsplit(".", 1)[1].split("+")
    assert maturities == ["SR_3M", "SR_1Y", "SR_2Y", "SR_5Y", "SR_10Y", "SR_30Y"]
    assert "*" not in key and ".." not in key


def test_ecb_fm_validation_pairs_match() -> None:
    for table_id, table in _tables().items():
        expected = TABLES[table_id]
        assert len(table["validations"]) == 1
        validation = table["validations"][0]
        ref = f"{NAMESPACE}.{table_id}"

        assert validation["id"] == ref
        assert validation["release"] == "latest"
        assert validation["source_release_floats"] is True
        assert validation["compare"] == "exact"
        assert validation["order_by"] == expected["order_by"]
        assert validation["limit"] == expected["limit"]
        assert f"'{expected['url']}'" in validation["direct_sql"]
        assert f"FROM {ref}" in validation["odd_sql"]
        assert "httpfs" not in validation["odd_sql"]

        def _select_list(sql: str) -> str:
            return sql[sql.index("SELECT") : sql.index("FROM")]

        assert _select_list(validation["direct_sql"]) == _select_list(validation["odd_sql"])
        tail = f"{expected['where']}\nORDER BY {', '.join(expected['order_by'])}\nLIMIT {expected['limit']};"
        assert tail in validation["direct_sql"]
        assert tail in validation["odd_sql"]


def test_ecb_fm_discovery_rows_match_tables() -> None:
    discover_sql = _load_source()["discovery"]["discover_sql"]

    assert discover_sql.count(";") == 1
    assert discover_sql.count("UNION ALL") == 2
    assert discover_sql.count("'read_csv_auto' AS reader") == 3
    options = [json.loads(m) for m in re.findall(r"'(\{.*\})' AS reader_options", discover_sql)]
    assert options == [{"header": True}] * 3
    for table_id, expected in TABLES.items():
        assert f"'{table_id}' AS name" in discover_sql
        assert f"'{expected['url']}' AS path" in discover_sql


def test_ecb_fm_discover_sql_avoids_blocked_tokens() -> None:
    discover_sql = _load_source()["discovery"]["discover_sql"]
    tokens = set(re.findall(r"[A-Za-z0-9]+", discover_sql.lower()))
    assert not tokens & BLOCKED_SQL_TOKENS


def test_ecb_fm_metadata_covers_columns_latency_and_smoke() -> None:
    for table_id, table in _tables().items():
        expected = TABLES[table_id]
        columns_hint = table["columns_hint"]
        for column in ("KEY", "TIME_PERIOD", "OBS_VALUE", "OBS_STATUS", "TITLE"):
            assert column in columns_hint
        assert all(isinstance(value, str) and value for value in columns_hint.values())
        for item in [*table["ask_for"], *table["warnings"]]:
            assert isinstance(item, str)
            assert len(item) > 20
        warnings = "\n".join(table["warnings"])
        assert expected["warning"] in warnings
        assert expected["smoke"] in warnings
        assert "slow on cold keys" in warnings
        assert "Source: ECB statistics" in warnings


def test_ecb_fm_namespace_is_distinct_from_ecb_exr() -> None:
    registry = load_registry(REGISTRY_PATH)
    namespaces = {
        source["id"]: source.get("discovery", {}).get("namespace")
        for source in registry["sources"]
    }
    assert namespaces["ecb.exr.exchange-rates"] == "odd.ecb_exr.latest"
    assert [sid for sid, ns in namespaces.items() if ns == NAMESPACE] == [SOURCE_ID]
