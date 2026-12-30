from __future__ import annotations

import json
import re
from pathlib import Path

import duckdb

from odd.registry import load_registry

SOURCE_ID = "hmrc_uktradeinfo.rts"
NAMESPACE = "odd.hmrc_uktradeinfo_rts.latest"
BASE_URL = "https://api.uktradeinfo.com/"
CSV_HEADER = "MonthId,FlowTypeId,GovRegionId,CountryId,CommoditySitc2Id,Value,NetMass\r\n"
# Words the native source SQL policy rejects, also inside string literals.
BLOCKED_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
}  # fmt: skip


def _slice(quarter: int, region: int) -> str:
    return f"{BASE_URL}RTS?$filter=MonthId%20eq%20{quarter}%20and%20GovRegionId%20eq%20{region}&$format=csv"


def _source() -> dict:
    registry = load_registry(Path("registry/sources.yml"))
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _tables() -> dict[str, dict]:
    return {table["id"]: table for table in _source()["tables"]}


def _paths() -> dict[str, str]:
    rows = duckdb.connect().execute(_source()["discovery"]["discover_sql"].rstrip().rstrip(";")).fetchall()
    assert all(reader == "sql" for _, reader, _ in rows)
    return {name: path for name, _, path in rows}


def _urls(sql: str) -> list[str]:
    return re.findall(r"'(https://[^']+)'", sql)


def _rows(table_id: str, sql: str, where: str = "true") -> list[tuple]:
    result = duckdb.connect().execute(f"SELECT * FROM ({sql}) WHERE {where} ORDER BY ALL")
    assert [column[0] for column in result.description] == list(_tables()[table_id]["columns_hint"])
    return result.fetchall()


def _local_trade(tmp_path: Path, answers: dict[str, str]) -> str:
    """The facade SQL over local files that keep the URL's query string as file name."""
    for url, body in answers.items():
        (tmp_path / url.removeprefix(BASE_URL).replace("?", "_")).write_text(body, encoding="utf-8", newline="")
    sql = _paths()["regional_trade"]
    files = ", ".join(f"'{tmp_path}/{url.removeprefix(BASE_URL).replace('?', '_')}'" for url in answers)
    return re.sub(r"read_csv\(\[.*?\]", lambda _: f"read_csv([{files}]", sql, flags=re.DOTALL)


def test_source_metadata() -> None:
    source = _source()
    assert source["status"] == "candidate"
    assert source["categories"] == ["trade"]
    assert "Open Government Licence v3.0" in source["attribution"]
    assert source["discovery"]["namespace"] == NAMESPACE
    # The host answers 404 to HEAD.
    assert source["discovery"]["force_download"] is True
    assert list(_tables()) == ["regional_trade", "region", "sitc"]


def test_validation_pairs_use_facades() -> None:
    for table_id, table in _tables().items():
        [validation] = table["validations"]
        assert table["ref"] == validation["id"] == f"{NAMESPACE}.{table_id}"
        assert validation["compare"] == "exact"
        assert BASE_URL in validation["direct_sql"]
        assert f"FROM {table['ref']}" in validation["odd_sql"]
        assert "read_json" not in validation["odd_sql"]


def test_discovery_is_safe_and_reads_every_slice() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]
    assert discover_sql.count(";") == 1
    paths = _paths()
    for sql in (discover_sql, *paths.values()):
        assert not set(re.findall(r"[a-z0-9_]+", sql.lower())) & BLOCKED_TOKENS
        # The API rejects $orderby with HTTP 403.
        assert "orderby" not in sql.lower()

    # A missing slice would silently drop trade.
    urls = _urls(paths["regional_trade"])
    last = max(int(re.search(r"MonthId%20eq%20(\d{6})", url).group(1)) for url in urls)
    assert last >= 202610
    quarters = [year * 100 + month for year in range(2013, last // 100 + 1) for month in (1, 4, 7, 10)]
    expected = [_slice(quarter, region) for quarter in quarters if quarter <= last for region in range(1, 15)]
    assert urls == expected
    assert _urls(paths["region"]) == [f"{BASE_URL}Region"]
    assert _urls(paths["sitc"]) == [f"{BASE_URL}SITC"]


def test_trade_rows_and_quarter_without_data(tmp_path: Path) -> None:
    sql = _local_trade(
        tmp_path,
        {
            _slice(202507, 1): CSV_HEADER + "202507,4,1,400,68,117733357,14205\r\n202507,3,1,1,0,190.5,3\r\n",
            _slice(202507, 14): CSV_HEADER + "202507,4,14,962,99,10,0\r\n",
            # The API answers 200 with an empty body.
            _slice(202610, 1): "",
        },
    )
    assert _rows("regional_trade", sql) == [
        (202507, 3, 1, 1, 0, 190.5, 3.0),
        (202507, 4, 1, 400, 68, 117733357.0, 14205.0),
        (202507, 4, 14, 962, 99, 10.0, 0.0),
    ]


def test_quarter_and_region_filters_prune_requests(tmp_path: Path) -> None:
    broken = CSV_HEADER + "broken,row\r\n"
    sql = _local_trade(
        tmp_path,
        {
            _slice(202504, 1): broken,
            _slice(202507, 1): CSV_HEADER + "202507,4,1,400,68,5,6\r\n",
            _slice(202507, 11): broken,
        },
    )
    # Broken files prove that the pruned slices are never read.
    assert _rows("regional_trade", sql, "quarter_start = 202507 AND region_id = 1") == [
        (202507, 4, 1, 400, 68, 5.0, 6.0)
    ]
    assert len(_rows("regional_trade", sql, "quarter_start >= 202507 AND region_id IN (1, 2)")) == 1


def test_lookups_flatten_odata(tmp_path: Path) -> None:
    fixtures = {
        "region": {
            "RegionId": 1, "RegionCodeNumeric": "NE", "RegionGroupCodeAlpha": "EN",
            "RegionName": "North East", "RegionGroupName": "England",
        },
        "sitc": {
            "CommoditySitcId": 0, "SitcCode": "00", "Sitc1Code": "0", "Sitc2Code": "00", "Sitc3Code": None,
            "Sitc4Code": None, "Sitc1Desc": "Food & live animals", "Sitc2Desc": "Live animals",
            "Sitc3Desc": None, "Sitc4Desc": None, "SitcDesc": "Live animals",
        },
    }  # fmt: skip
    expected = {
        "region": [(1, "NE", "North East", "EN", "England")],
        "sitc": [(0, "00", "0", "00", "Food & live animals", "Live animals", "Live animals")],
    }
    for table_id, row in fixtures.items():
        fixture = tmp_path / f"{table_id}.json"
        fixture.write_text(json.dumps({"@odata.context": "x", "value": [row]}), encoding="utf-8")
        sql = _paths()[table_id]
        [url] = _urls(sql)
        assert _rows(table_id, sql.replace(url, str(fixture))) == expected[table_id]


def test_warnings_cover_pitfalls() -> None:
    warnings = " ".join(_tables()["regional_trade"]["warnings"])
    assert "Always filter quarter_start or region_id" in warnings
    assert "60 requests per minute" in warnings
    assert "include EU partners" in warnings
    assert "Regions 13 and 14" in warnings
    assert "groups, not countries" in warnings
    assert "multiplies the trade values" in " ".join(_tables()["sitc"]["warnings"])
