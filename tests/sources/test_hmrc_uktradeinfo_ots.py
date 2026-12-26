from __future__ import annotations

import re
from pathlib import Path

import duckdb

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "hmrc_uktradeinfo.ots"
NAMESPACE = "odd.hmrc_uktradeinfo.latest"
OTS_URL = (
    "https://api.uktradeinfo.com/OTS?$filter=MonthId%20eq%20202506%20and%20"
    "FlowTypeId%20eq%203%20and%20CommodityId%20eq%2027090090"
)
TABLE_URLS = {
    "ots": OTS_URL,
    "country": "https://api.uktradeinfo.com/Country",
    "port": "https://api.uktradeinfo.com/Port",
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


def test_hmrc_uktradeinfo_is_an_ogl_get_only_api_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert "Open Government Licence v3.0" in source["attribution"]
    assert "open-government-licence/version/3" in source["license_url"]
    assert source["discovery"]["namespace"] == NAMESPACE
    assert [table["id"] for table in source["tables"]] == ["ots", "country", "port"]
    for legacy_field in ("duckdb", "description", "homepage", "ai", "tags", "topics"):
        assert legacy_field not in source


def test_hmrc_uktradeinfo_validation_pairs_download_whole_files_and_use_facades() -> None:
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
        assert not any("force_download" in warning for warning in table.get("warnings") or [])


def test_hmrc_uktradeinfo_discovery_is_safe_and_bounded() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]

    tokens = set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower()))
    assert not tokens & BLOCKED_TOKENS
    assert discover_sql.count(";") == 1
    # $orderby is rejected upstream with HTTP 403; sorting happens in DuckDB.
    assert "orderby" not in discover_sql.lower()

    rows = _discovery_rows()
    assert [(name, reader) for name, reader, _ in rows] == [("ots", "sql"), ("country", "sql"), ("port", "sql")]
    for name, _, path in rows:
        assert f"read_json_auto('{TABLE_URLS[name]}')" in path
        assert ";" not in path


def test_hmrc_uktradeinfo_discovery_paths_flatten_odata_fixture(tmp_path: Path) -> None:
    fixtures = {
        "ots": (
            '{"@odata.context":"x","value":[{"MonthId":202506,"FlowTypeId":3,"SuppressionIndex":0,'
            '"CommodityId":27090090,"CommoditySitcId":33300,"CountryId":28,"PortId":163,'
            '"Value":261972457.0,"NetMass":673484526.0,"SuppUnit":0.0}]}'
        ),
        "country": (
            '{"@odata.context":"x","value":[{"CountryId":28,"CountryCodeNumeric":"028","RegionId":"006",'
            '"CountryName":"Norway","CountryCodeAlpha":"NO","Area1":"2","Area2":"012","Area3":"018",'
            '"Area4":"","Area5":"","Area1a":"Western Europe exc EU","Area2a":"EEA/EFTA",'
            '"Area3a":"Total Developed Countries exc EC","Area4a":"","Area5a":""}]}'
        ),
        "port": (
            '{"@odata.context":"x","value":[{"PortId":163,"PortCodeNumeric":"163",'
            '"PortCodeAlpha":"PHD","PortName":"Peterhead"}]}'
        ),
    }
    tables = {table["id"]: table for table in _source()["tables"]}
    for name, _, path in _discovery_rows():
        fixture = tmp_path / f"{name}.json"
        fixture.write_text(fixtures[name], encoding="utf-8")
        con = duckdb.connect()
        relation = con.execute(path.replace(TABLE_URLS[name], str(fixture)))
        columns = [column[0] for column in relation.description]
        row = relation.fetchone()
        assert row is not None
        # Every columns_hint key is a real facade column (the canary checks them).
        assert set(tables[name]["columns_hint"]) <= set(columns)
        assert all(column == column.lower() for column in columns)
        record = dict(zip(columns, row))
        if name == "ots":
            assert (record["month_id"], record["country_id"], record["port_id"], record["value"]) == (
                202506, 28, 163, 261972457.0,
            )
        elif name == "country":
            assert (record["country_code_alpha"], record["country_name"]) == ("NO", "Norway")
        else:
            assert (record["port_code_alpha"], record["port_name"]) == ("PHD", "Peterhead")


def test_hmrc_uktradeinfo_warnings_cover_api_pitfalls() -> None:
    [ots] = [table for table in _source()["tables"] if table["id"] == "ots"]
    warnings = "\n".join(ots["warnings"]).casefold()

    assert "fixed bounded" in warnings
    assert "40,000" in warnings
    assert "$orderby" in warnings
    assert "rate limited" in warnings
    assert "gbp" in warnings
    assert "suppression_index" in warnings
