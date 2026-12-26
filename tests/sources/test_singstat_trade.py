from __future__ import annotations

import re
from pathlib import Path

import duckdb

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "singstat.trade"
NAMESPACE = "odd.singstat.latest"
BASE_URL = "https://tablebuilder.singstat.gov.sg/api/table/tabledata"
SLICE = "timeFilter=2025%20Oct&markets=MALAYSIA&search=8542&limit=5000"
TABLE_URLS = {
    "trade_value": f"{BASE_URL}/T010001?{SLICE}",
    "trade_volume": f"{BASE_URL}/T010002?{SLICE}",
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


def test_singstat_trade_is_an_open_data_licence_get_only_api_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["license_url"] == "https://data.gov.sg/open-data-licence"
    assert "Singapore Open Data Licence" in source["attribution"]
    assert "T010001" in source["attribution"] and "T010002" in source["attribution"]
    assert source["discovery"]["namespace"] == NAMESPACE
    assert [table["id"] for table in source["tables"]] == ["trade_value", "trade_volume"]
    for legacy_field in ("duckdb", "description", "homepage", "ai", "tags", "topics"):
        assert legacy_field not in source


def test_singstat_trade_validation_pairs_download_whole_files_and_use_facades() -> None:
    # GET-only API: HEAD returns 404. The source declares it; the facade needs no SET (#1434).
    assert _source()["discovery"]["force_download"] is True
    for table in _source()["tables"]:
        [validation] = table["validations"]
        assert table["ref"] == f"{NAMESPACE}.{table['id']}"
        assert validation["id"] == table["ref"]
        assert validation["compare"] == "exact"
        assert validation["source_release"] == "2025 Oct"
        assert f"read_json_auto('{TABLE_URLS[table['id']]}')" in validation["direct_sql"]
        assert f"FROM {table['ref']}" in validation["odd_sql"]
        assert "read_json" not in validation["odd_sql"]
        assert "SET force_download = true;" in validation["direct_sql"]
        assert "force_download" not in validation["odd_sql"]
        assert not any("force_download" in warning for warning in table["warnings"])


def test_singstat_trade_discovery_is_safe_and_bounded() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]

    tokens = set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower()))
    assert not tokens & BLOCKED_TOKENS
    assert discover_sql.count(";") == 1

    rows = _discovery_rows()
    assert [(name, reader) for name, reader, _ in rows] == [("trade_value", "sql"), ("trade_volume", "sql")]
    for name, _, path in rows:
        assert f"read_json_auto('{TABLE_URLS[name]}')" in path
        assert ";" not in path
        # timeFilter is mandatory and filters keep the slice under the 5,000-row page cap.
        assert "timeFilter=" in path and "markets=" in path and "search=" in path


def test_singstat_trade_discovery_paths_flatten_table_builder_fixture(tmp_path: Path) -> None:
    hs2 = "85 - ELECTRICAL MACHINERY"
    fixtures = {
        "trade_value": (
            '{"Data":{"id":"T010001","rows":['
            f'{{"hs2Products":"{hs2}","hs4Products":"","hs6Products":"","hs8Products":"",'
            '"market":"MALAYSIA","tradeType":"RE-EXPORTS","period":"2025 Oct","value":"900"},'
            f'{{"hs2Products":"{hs2}","hs4Products":"8542 - ICS","hs6Products":"854232 - MEMORIES",'
            '"hs8Products":"85423200 - MEMORIES (MIL)","market":"MALAYSIA","tradeType":"RE-EXPORTS",'
            '"period":"2025 Oct","value":"50884"}],"isMore":false,"nextCursor":null},'
            '"StatusCode":200,"Message":""}'
        ),
        "trade_volume": (
            '{"Data":{"id":"T010002","rows":['
            '{"hs8Products":"85423200 - MEMORIES (MIL)","market":"MALAYSIA",'
            '"tradeType":"RE-EXPORTS","period":"2025 Oct","quantity":"23146"}],'
            '"isMore":false,"nextCursor":null},"StatusCode":200,"Message":""}'
        ),
    }
    tables = {table["id"]: table for table in _source()["tables"]}
    for name, _, path in _discovery_rows():
        fixture = tmp_path / f"{name}.json"
        fixture.write_text(fixtures[name], encoding="utf-8")
        relation = duckdb.connect().execute(path.replace(TABLE_URLS[name], str(fixture)))
        columns = [column[0] for column in relation.description]
        records = [dict(zip(columns, row)) for row in relation.fetchall()]
        # Every columns_hint key is a real facade column (the canary checks them).
        assert set(tables[name]["columns_hint"]) <= set(columns)
        assert all(column == column.lower() for column in columns)
        if name == "trade_value":
            subtotal, line = records
            assert (subtotal["hs4_product"], subtotal["hs8_product"], subtotal["value_sgd_thousand"]) == (
                None,
                None,
                900,
            )
            assert (line["hs8_product"], line["trade_type"], line["period"], line["value_sgd_thousand"]) == (
                "85423200 - MEMORIES (MIL)",
                "RE-EXPORTS",
                "2025 Oct",
                50884,
            )
        else:
            [record] = records
            assert (record["hs8_product"], record["market"], record["quantity"]) == (
                "85423200 - MEMORIES (MIL)",
                "MALAYSIA",
                23146,
            )


def test_singstat_trade_warnings_cover_api_pitfalls() -> None:
    [value] = [table for table in _source()["tables"] if table["id"] == "trade_value"]
    warnings = "\n".join(value["warnings"]).casefold()

    assert "fixed bounded" in warnings
    assert "5,000" in warnings
    assert "timefilter" in warnings
    assert "hierarchy" in warnings
    assert "domestic exports plus re-exports" in warnings
    assert "world" in warnings
    assert "beta" in warnings
    assert "cepii.baci" in warnings
