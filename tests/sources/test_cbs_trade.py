from __future__ import annotations

import re
from pathlib import Path

import duckdb

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "cbs.trade"
NAMESPACE = "odd.cbs.latest"
BASE_URL = "https://opendata.cbs.nl/ODataApi/odata"
CHINA_2025 = "Countries%20eq%20%27L008575%27%20and%20{sitc}substring(Periods,0,6)%20eq%20%272025MM%27"
TOTAL_GOODS = "SITC%20eq%20%27T001082%27%20and%20"
TABLE_URLS = {
    "trade_border_crossing": (
        f"{BASE_URL}/85429ENG/TypedDataSet?$format=json&$filter=" + CHINA_2025.format(sitc=TOTAL_GOODS)
    ),
    "trade_ownership_sitc3": f"{BASE_URL}/85428ENG/TypedDataSet?$format=json&$filter=" + CHINA_2025.format(sitc=""),
    "trade_ownership_key_figures": (
        f"{BASE_URL}/85427ENG/TypedDataSet?$format=json&$filter=" + CHINA_2025.format(sitc=TOTAL_GOODS)
    ),
    "countries": f"{BASE_URL}/85429ENG/Countries?$format=json",
    "sitc": f"{BASE_URL}/85428ENG/SITC?$format=json",
}
FACT_TABLES = ("trade_border_crossing", "trade_ownership_sitc3", "trade_ownership_key_figures")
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


def test_cbs_trade_is_a_cc_by_get_only_odata_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert "CC BY 4.0" in source["attribution"]
    for table_code in ("85429ENG", "85428ENG", "85427ENG"):
        assert table_code in source["attribution"]
    assert "creativecommons.org/licenses/by/4.0" in source["license_url"]
    assert source["discovery"]["namespace"] == NAMESPACE
    assert [table["id"] for table in source["tables"]] == list(TABLE_URLS)
    for legacy_field in ("duckdb", "description", "homepage", "ai", "tags", "topics"):
        assert legacy_field not in source


def test_cbs_trade_validation_pairs_download_whole_files_and_use_facades() -> None:
    # GET-only API: HEAD returns 404. The source declares it; the facade needs no SET (#1434).
    assert _source()["discovery"]["force_download"] is True
    for table in _source()["tables"]:
        [validation] = table["validations"]
        assert table["ref"] == f"{NAMESPACE}.{table['id']}"
        assert validation["id"] == table["ref"]
        assert validation["compare"] == "exact"
        assert f"read_json_auto('{TABLE_URLS[table['id']]}')" in validation["direct_sql"]
        assert f"FROM {table['ref']}" in validation["odd_sql"]
        assert "read_json" not in validation["odd_sql"]
        assert "SET force_download = true;" in validation["direct_sql"]
        assert "force_download" not in validation["odd_sql"]
        assert not any("force_download" in warning for warning in table["warnings"])


def test_cbs_trade_discovery_is_safe_and_bounded() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]

    tokens = set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower()))
    assert not tokens & BLOCKED_TOKENS
    assert discover_sql.count(";") == 1

    rows = _discovery_rows()
    assert [(name, reader) for name, reader, _ in rows] == [(name, "sql") for name in TABLE_URLS]
    for name, _, path in rows:
        assert f"read_json_auto('{TABLE_URLS[name]}')" in path
        assert ";" not in path
        # The 10,000-record API cap means every fact table must stay filtered.
        if name in FACT_TABLES:
            assert "$filter=Countries%20eq%20" in path
            assert "substring(Periods,0,6)%20eq%20%272025MM%27" in path


def test_cbs_trade_discovery_paths_flatten_and_trim_odata_fixture(tmp_path: Path) -> None:
    fixtures = {
        "trade_border_crossing": (
            '{"odata.metadata":"x","value":[{"ID":1,"Countries":"L008575","SITC":"T001082",'
            '"Periods":"2025MM01","TotalImportValue_1":7613,"InboundTransitValue_2":900,'
            '"TotalExportValue_3":1356,"ReExportValue_4":231,"ExportValueOfDutchProduct_5":1125,'
            '"OutboundTransitValue_6":880,"AnnualChangeInImportValue_7":1.5,"AnnualChangeInExportValue_8":null}]}'
        ),
        "trade_ownership_sitc3": (
            '{"odata.metadata":"x","value":[{"ID":1,"Countries":"L008575","SITC":"A018524",'
            '"Periods":"2025MM01","TotalImportValue_1":120,"TotalExportValue_2":80}]}'
        ),
        "trade_ownership_key_figures": (
            '{"odata.metadata":"x","value":[{"ID":1,"Countries":"L008575","SITC":"T001082",'
            '"Periods":"2025MM01","TotalImportValue_1":5000,"TotalExportValue_2":1500,"ReExportValue_3":300,'
            '"ExportValueOfDutchProduct_4":1200,"TradeBalance_5":-3500,'
            '"AnnualChangeInImportValue_6":2.0,"AnnualChangeInExportValue_7":-1.0}]}'
        ),
        "countries": (
            '{"odata.metadata":"x","value":[{"Key":"L008575","Title":"China",'
            '"Description":"GEO code alpha2: CN","CategoryGroupID":9}]}'
        ),
        "sitc": (
            '{"odata.metadata":"x","value":[{"Key":"T001082","Title":"Total goods",'
            '"Description":"","CategoryGroupID":13}]}'
        ),
    }
    tables = {table["id"]: table for table in _source()["tables"]}
    for name, _, path in _discovery_rows():
        fixture = tmp_path / f"{name}.json"
        fixture.write_text(fixtures[name], encoding="utf-8")
        relation = duckdb.connect().execute(path.replace(TABLE_URLS[name], str(fixture)))
        columns = [column[0] for column in relation.description]
        row = relation.fetchone()
        assert row is not None
        # Every columns_hint key is a real facade column (the canary checks them).
        assert set(tables[name]["columns_hint"]) == set(columns)
        assert all(column == column.lower() for column in columns)
        record = dict(zip(columns, row))
        if name == "trade_border_crossing":
            assert (
                record["country"],
                record["period"],
                record["import_value_meur"],
                record["export_value_meur"],
                record["reexport_value_meur"],
                record["dutch_product_export_value_meur"],
                record["outbound_transit_value_meur"],
            ) == ("L008575", "2025MM01", 7613, 1356, 231, 1125, 880)
        elif name == "trade_ownership_sitc3":
            assert (record["sitc"], record["import_value_meur"], record["export_value_meur"]) == ("A018524", 120, 80)
        elif name == "trade_ownership_key_figures":
            assert (record["reexport_value_meur"], record["trade_balance_meur"]) == (300, -3500)
        elif name == "countries":
            assert (record["country"], record["title"]) == ("L008575", "China")
        else:
            assert (record["sitc"], record["title"]) == ("T001082", "Total goods")


def test_cbs_trade_warnings_cover_api_pitfalls() -> None:
    tables = {table["id"]: table for table in _source()["tables"]}
    border = "\n".join(tables["trade_border_crossing"]["warnings"]).casefold()

    assert "fixed bounded" in border
    assert "10,000" in border
    assert "jj00" in border
    assert "substring(periods,0,6)" in border
    assert "change of ownership" in border
    assert "provisional" in border
    assert "eurostat.comext" in border
    sitc3 = "\n".join(tables["trade_ownership_sitc3"]["warnings"]).casefold()
    assert "multi-counts" in sitc3
    assert "truncated" in sitc3
