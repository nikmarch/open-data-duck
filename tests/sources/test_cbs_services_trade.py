from __future__ import annotations

import json
import re
from pathlib import Path
from urllib.parse import unquote

import duckdb

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "cbs.services-trade"
NAMESPACE = "odd.cbs_services_trade.latest"
BASE_URL = "https://opendata.cbs.nl/ODataApi/odata"
TABLES = ["services_by_country", "export_earnings", "services_trade_codes"]
# Every code of the Services dimension of 84765ENG, in CBS order.
SERVICE_CODES = [
    "T001039", "A007791", "A007792", "A007793", "A007794", "A007795", "A007796", "A007797", "A007798", "A007799",
    "A007800", "A007801", "A007802", "A007803", "A007804", "A007805", "A007822", "A007823", "A007824", "A007825",
    "A007826", "A007827", "A007828", "A007829", "A007830", "A007831", "A007834", "A007844", "A007847", "A007856",
    "A007857", "A007858", "A007864", "A007867", "A007868", "A007873", "A007879", "A007891", "A007892", "A007898",
    "A007903",
]
LEVEL_1 = {
    "A007791", "A007792", "A007793", "A007823", "A007831", "A007834", "A007844", "A007847", "A007856", "A007867",
    "A007891", "A007903",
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


def _discovery_paths() -> dict[str, str]:
    discover_sql = _source()["discovery"]["discover_sql"]
    rows = duckdb.connect().execute(discover_sql.rstrip().rstrip(";")).fetchall()
    assert all(reader == "sql" for _, reader, _ in rows)
    return {name: path for name, _, path in rows}


def _urls(sql: str) -> list[str]:
    return re.findall(r"'(https://[^']+)'", sql)


def _records(sql: str, tmp_path: Path, rows_by_url: dict[str, list[dict]]) -> list[dict]:
    for index, (url, rows) in enumerate(rows_by_url.items()):
        fixture = tmp_path / f"fixture_{index}.json"
        fixture.write_text(json.dumps({"odata.metadata": "x", "value": rows}), encoding="utf-8")
        assert f"'{url}'" in sql
        sql = sql.replace(f"'{url}'", f"'{fixture}'")
    relation = duckdb.connect().execute(sql)
    columns = [column[0] for column in relation.description]
    return [dict(zip(columns, row)) for row in relation.fetchall()]


def test_cbs_services_trade_is_a_cc_by_get_only_odata_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["categories"] == ["trade"]
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert "CC BY 4.0" in source["attribution"]
    for dataset in ("84765ENG", "86068ENG"):
        assert dataset in source["attribution"]
    assert source["discovery"]["namespace"] == NAMESPACE
    assert source["discovery"]["force_download"] is True
    assert list(_tables()) == TABLES


def test_cbs_services_trade_validation_pairs_use_facades() -> None:
    for table in _tables().values():
        [validation] = table["validations"]
        assert table["ref"] == f"{NAMESPACE}.{table['id']}"
        assert validation["id"] == table["ref"]
        assert validation["compare"] == "exact"
        assert f"read_json_auto('{BASE_URL}/" in validation["direct_sql"]
        assert "SET force_download = true;" in validation["direct_sql"]
        assert f"FROM {table['ref']}" in validation["odd_sql"]
        assert "read_json" not in validation["odd_sql"]
        assert "force_download" not in validation["odd_sql"]
    # The facade casts the HUGEINT the JSON reader infers to BIGINT; the control must match.
    direct = _tables()["services_by_country"]["validations"][0]["direct_sql"]
    assert direct.count("AS BIGINT)") == 3


def test_cbs_services_trade_discovery_is_safe_and_covers_every_service() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]
    assert not set(re.findall(r"[a-z0-9_]+", discover_sql.lower())) & BLOCKED_TOKENS
    assert discover_sql.count(";") == 1

    paths = _discovery_paths()
    assert list(paths) == TABLES
    # A missing slice would silently drop one type of service.
    urls = [unquote(url) for url in _urls(paths["services_by_country"])]
    assert [re.findall(r"eq '([^']+)'", url) for url in urls] == [[code] for code in SERVICE_CODES]
    assert len(set(urls)) == 41
    assert _urls(paths["export_earnings"]) == [f"{BASE_URL}/86068ENG/TypedDataSet?$format=json"]


def test_cbs_services_trade_services_path_flattens_periods_levels_and_groups(tmp_path: Path) -> None:
    sql = _discovery_paths()["services_by_country"]
    partners = {
        "T001047": "world", "L007933": "continent", "L009506": "sub_continent", "L008521": "sub_continent",
        "L008592": "country",
        "L007935": "eu", "L009511": "eurozone", "L009514": "other", "L999999": "country",
    }
    periods = ["2024KW04", "2024JJ00", "2026KW03"]
    rows_by_url = {
        url: [
            {
                "ID": i, "Services": code, "Countries": partner, "Periods": period,
                # Bermuda-style rows: net present while both parts are confidential.
                "ImportsOfServices_1": None if partner == "L009514" else 100,
                "ExportsOfServices_2": None if partner == "L009514" else 160,
                "NetServices_3": 60,
            }
            for i, (partner, period) in enumerate((p, q) for p in partners for q in periods)
        ]
        for url, code in zip(_urls(sql), SERVICE_CODES)
    }

    records = _records(sql, tmp_path, rows_by_url)
    assert list(records[0]) == list(_tables()["services_by_country"]["columns_hint"])
    assert len(records) == 41 * len(partners) * len(periods)
    assert {(r["period_code"], r["year"], r["quarter"]) for r in records} == {
        ("2024KW04", 2024, 4), ("2024JJ00", 2024, None), ("2026KW03", 2026, 3),
    }
    assert {r["partner_code"]: r["partner_group"] for r in records} == partners
    levels = {r["service_code"]: r["service_level"] for r in records}
    assert levels["T001039"] == 0
    assert {code for code, level in levels.items() if level == 1} == LEVEL_1
    assert sorted(levels.values()).count(2) == 14
    assert sorted(levels.values()).count(3) == 14
    assert levels["A007794"] == 2 and levels["A007795"] == 3
    world = next(r for r in records if r["partner_code"] == "T001047" and r["service_code"] == "T001039")
    assert (world["imports_eur_million"], world["exports_eur_million"], world["net_eur_million"]) == (100, 160, 60)
    other = next(r for r in records if r["partner_code"] == "L009514")
    assert (other["imports_eur_million"], other["exports_eur_million"], other["net_eur_million"]) == (None, None, 60)


def test_cbs_services_trade_earnings_and_codes_paths(tmp_path: Path) -> None:
    paths = _discovery_paths()
    [earnings_url] = _urls(paths["export_earnings"])
    flows = {"T001295": "total", "A051717": "goods", "A041807": "dutch_products", "A041808": "re_exports",
             "A041809": "services", "A999999": None}
    earnings = _records(
        paths["export_earnings"],
        tmp_path,
        {
            earnings_url: [
                {
                    "ID": i, "ExportFlows": code, "Periods": "2025JJ00", "ExportValue_1": 955.3,
                    "ValueAddedDueToExports_2": 398.7, "ValueAddedAsPercentageOfGdp_3": 34.1,
                    "ValueAddedAsAPercentageOfExport_4": 41.7, "ImportsIntermediateGoodsAndServices_5": 556.6,
                    "ImportsForReExports_6": 296.7, "LabourVolume_7": 2588.9, "ShareInDutchLabourVolume_8": 30.8,
                }
                for i, code in enumerate(flows)
            ]
        },
    )
    assert list(earnings[0]) == list(_tables()["export_earnings"]["columns_hint"])
    # An unknown new code must stay in the output, without a label.
    assert {r["flow_code"]: r["flow"] for r in earnings} == flows
    total = next(r for r in earnings if r["flow"] == "total")
    assert (total["year"], total["exports_eur_billion"], total["labour_years_thousand"], total["labour_pct_total"]) == (
        2025, 955.3, 2588.9, 30.8,
    )

    urls = _urls(paths["services_trade_codes"])
    codes = _records(
        paths["services_trade_codes"],
        tmp_path,
        {url: [{"Key": "T001047", "Title": url.split("/")[-1].split("?")[0], "Description": ""}] for url in urls},
    )
    assert list(codes[0]) == list(_tables()["services_trade_codes"]["columns_hint"])
    assert {(r["dimension"], r["code"], r["title"]) for r in codes} == {
        ("partner_code", "T001047", "Countries"),
        ("service_code", "T001047", "Services"),
        ("flow_code", "T001047", "ExportFlows"),
    }


def test_cbs_services_trade_warnings_cover_pitfalls() -> None:
    tables = _tables()
    services = "\n".join(tables["services_by_country"]["warnings"])
    earnings = "\n".join(tables["export_earnings"]["warnings"])

    assert "quarter IS NULL" in services
    assert "service_level" in services
    assert "partner_group" in services
    assert "NULL means unknown or confidential" in services
    assert "provisional" in services
    assert "million euros" in services and "billion euros" in services
    assert "41 requests" in services
    assert "total = goods + services" in earnings
    assert "billion euros" in earnings
