from __future__ import annotations

import re
from pathlib import Path

import duckdb

from odd.registry import load_registry

ROW_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "cbs_il.trade"
NAMESPACE = "odd.cbs_il.latest"
BASE_URL = "https://apis.cbs.gov.il/series/data/path?id="
SUFFIX = "&format=csv&download=false&lang=en&pagesize=1000"
TABLE_URLS = {
    "country_monthly": f"{BASE_URL}8,4,8&unit=9&startPeriod=01-2024{SUFFIX}",
    "commodity_partner_monthly": f"{BASE_URL}8,5,2,16&unit=9&startPeriod=01-2025&endPeriod=12-2025{SUFFIX}",
    "trade_balance_monthly": f"{BASE_URL}8,1,1&unit=9{SUFFIX}",
}
COLUMNS = {
    "country_monthly": ["region", "partner", "flow", "unit", "period", "value", "series_id", "updated"],
    "commodity_partner_monthly": [
        "flow", "hs_section_code", "hs_section", "partner", "unit", "period", "value", "series_id", "updated",
    ],
    "trade_balance_monthly": ["aggregate", "data_type", "unit", "period", "value", "series_id", "updated"],
}
BLOCKED_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
    "getvariable", "current_setting", "duckdb_settings", "duckdb_secrets",
}
# The 29-column long format the CBS Time Series API emits with format=csv.
API_HEADER = (
    "page_current_page,page_last_page,page_total_items,page_page_size,id,"
    "path_level1_value,path_level1_name,path_level2_value,path_level2_name,"
    "path_level3_value,path_level3_name,path_level4_value,path_level4_name,"
    "path_name_id_value,path_name_id_name,calc_value,calc_name,data_value,data_name,"
    "price_value,price_name,time_value,time_name,unit_value,unit_name,precis,update,"
    "obs_time_period,obs_value"
)


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _tables() -> dict[str, dict]:
    return {table["id"]: table for table in _source()["tables"]}


def _discovery_rows() -> list[tuple]:
    discover_sql = _source()["discovery"]["discover_sql"]
    return duckdb.connect().execute(discover_sql.rstrip().rstrip(";")).fetchall()


def _csv_row(**overrides: object) -> str:
    values = {
        "page_current_page": 1, "page_last_page": 1, "page_total_items": 16, "page_page_size": 1000,
        "id": 95, "path_level1_value": 8, "path_level1_name": "Foreign Trade",
        "path_level2_value": 4, "path_level2_name": "Imports and Exports by Trade Countries",
        "path_level3_value": 8, "path_level3_name": "North America",
        "path_level4_value": 2, "path_level4_name": "U.S.A.",
        "path_name_id_value": 95, "path_name_id_name": "Exports| Total",
        "calc_value": 0, "calc_name": "", "data_value": 60, "data_name": "Original Data (In US$)",
        "price_value": 0, "price_name": "", "time_value": 3, "time_name": "Month",
        "unit_value": 9, "unit_name": "$ millions", "precis": 1, "update": "2026-12-15",
        "obs_time_period": "2025-07", "obs_value": 1524.7,
    }
    values.update(overrides)
    return ",".join("" if value is None else str(value) for value in values.values())


def test_cbs_il_trade_is_a_keyless_csv_api_source_under_the_cbs_end_user_license() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["license_url"] == "https://www.cbs.gov.il/en/Pages/Enduser-license.aspx"
    assert "Central Bureau of Statistics (CBS), Israel" in source["attribution"]
    assert "Enduser-license" in source["attribution"]
    assert "Changes:" in source["attribution"]  # the licence asks for modifications to be stated
    assert "customs declarations" in source["authority"]
    assert source["discovery"]["namespace"] == NAMESPACE
    assert list(_tables()) == list(TABLE_URLS)
    assert source["release"]["latest"]["method"] == "static-api-sample"
    assert source["release"]["latest"]["source_release"] == "2026-11"
    for legacy_field in ("duckdb", "description", "homepage", "ai", "tags", "topics", "auth"):
        assert legacy_field not in source


def test_cbs_il_trade_tables_carry_row_estimates_and_bounded_sample_warnings() -> None:
    for table_id, table in _tables().items():
        assert table["ref"] == f"{NAMESPACE}.{table_id}"
        assert list(table["columns_hint"]) == COLUMNS[table_id]
        assert table["rows_basis"] == "full"
        assert ROW_DATE.fullmatch(table["rows_as_of"])
        assert table["rows_estimate"] > 0
        warnings = "\n".join(table["warnings"]).casefold()
        assert "force_download" not in warnings
        assert "provisional" in warnings
        assert "smoke sample on 2026-12-21" in warnings
    country = "\n".join(_tables()["country_monthly"]["warnings"]).casefold()
    assert "fixed bounded validation sample" in country
    assert "unit=7" in country
    assert "excuding diamonds" in country
    assert "census.foreign-trade" in country
    assert "end-user license" in country
    commodity = "\n".join(_tables()["commodity_partner_monthly"]["warnings"]).casefold()
    assert "grand total" in commodity
    assert "data_name" in commodity
    assert "22 and 23" in commodity
    balance = "\n".join(_tables()["trade_balance_monthly"]["warnings"]).casefold()
    assert "data_type" in balance
    assert "positive number" in balance
    assert "8,1,2" in balance


def test_cbs_il_trade_validation_pairs_download_whole_files_and_read_the_same_url() -> None:
    assert _source()["discovery"]["force_download"] is True
    for table_id, table in _tables().items():
        [validation] = table["validations"]
        assert validation["id"] == table["ref"]
        assert validation["release"] == "latest"
        assert validation["source_release"] == "2026-11"
        assert validation["compare"] == "exact"
        assert f"read_csv_auto('{TABLE_URLS[table_id]}')" in validation["direct_sql"]
        assert f"FROM {table['ref']}" in validation["odd_sql"]
        assert "read_csv" not in validation["odd_sql"]
        # apis.cbs.gov.il answers HEAD with a JSON stub; the direct control sets force_download,
        # the facade gets it from the source declaration.
        assert "SET force_download = true;" in validation["direct_sql"]
        assert "force_download" not in validation["odd_sql"]
        for sql in (validation["direct_sql"], validation["odd_sql"]):
            assert sql.count("LIMIT") == 1
        limit = re.search(r"LIMIT (\d+);", validation["odd_sql"])
        assert limit is not None and validation["limit"] == int(limit.group(1))
    commodity = _tables()["commodity_partner_monthly"]["validations"][0]
    # The direct side must apply the data_name filter the facade bakes in (UAE NIS series leak).
    assert "WHERE data_name = 'Original Data (In US$)' AND partner <> 'Grand Total'" in commodity["direct_sql"]
    assert "WHERE partner <> 'Grand Total'" in commodity["odd_sql"]


def test_cbs_il_trade_discovery_is_safe_bounded_and_avoids_the_update_column_name() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]

    # Native ValidateSourceControlledSql rejects semicolons and blocked tokens;
    # the API's `update` column is one of them, hence the positional #27.
    tokens = set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower()))
    assert not tokens & BLOCKED_TOKENS
    assert discover_sql.count(";") == 1

    rows = _discovery_rows()
    assert [(name, reader) for name, reader, _ in rows] == [(name, "sql") for name in TABLE_URLS]
    for name, _, path in rows:
        assert f"read_csv_auto('{TABLE_URLS[name]}')" in path
        assert ";" not in path
        assert "#27 AS updated" in path
        assert "unit=9" in path
        # Latency scales with series x months: every path is bounded by a
        # subject path (never the bare 8,4 or 8,5) and the fact tables by period.
        assert "id=8,4&" not in path and "id=8,5&" not in path
        if name != "trade_balance_monthly":
            assert "startPeriod=" in path


def test_cbs_il_trade_discovery_paths_rename_the_long_format_fixture(tmp_path: Path) -> None:
    fixtures = {
        "country_monthly": [
            API_HEADER,
            _csv_row(),
            _csv_row(id=96, path_name_id_value=96, path_name_id_name="Imports| Total", obs_value=874.2),
            _csv_row(id=51530, path_level4_value=4, path_level4_name="Canada", obs_time_period="2026-11", obs_value=56.0),
        ],
        "commodity_partner_monthly": [
            API_HEADER,
            _csv_row(
                id=233001, path_level2_value=5, path_level2_name="Imports and Exports by Commodity Groups",
                path_level3_value=2, path_level3_name="EXPORTS", path_level4_value=16,
                path_level4_name="XVI. Machinery| elect. equipment| image & sound recorders| and their parts",
                path_name_id_value=568, path_name_id_name="USA", obs_time_period="2025-01", obs_value=541.2,
            ),
            _csv_row(
                id=233057, path_level2_value=5, path_level3_value=2, path_level3_name="EXPORTS", path_level4_value=16,
                path_level4_name="XVI. Machinery| elect. equipment| image & sound recorders| and their parts",
                path_name_id_value=6982, path_name_id_name="United Arab Emirates", obs_time_period="2025-01", obs_value=12.5,
            ),
            # The UAE NIS series comes back under unit=9 with the USD unit label; the facade drops it.
            _csv_row(
                id=233078, path_level2_value=5, path_level3_value=2, path_level3_name="EXPORTS", path_level4_value=16,
                path_level4_name="XVI. Machinery| elect. equipment| image & sound recorders| and their parts",
                path_name_id_value=6982, path_name_id_name="United Arab Emirates", data_value=57,
                data_name="Original Data (In NIS)", obs_time_period="2025-01", obs_value=42.6,
            ),
        ],
        "trade_balance_monthly": [
            API_HEADER,
            _csv_row(
                id=5, path_level2_value=1, path_level2_name="Foreign Trade Balance| Net", path_level3_value=1,
                path_level3_name="Trade Deficit", path_level4_value=None, path_level4_name=None,
                path_name_id_value=2, path_name_id_name="Total", update="2026-12-10", obs_value=4232.9,
            ),
            _csv_row(
                id=624477, path_level2_value=1, path_level3_value=1, path_level3_name="Trade Deficit",
                path_level4_value=None, path_level4_name=None, path_name_id_value=45,
                path_name_id_name="Total Excl.Ships| Aircraft and Diamonds", data_value=61,
                data_name="Seasonal Adjusted Data (In US$)", update="2026-12-10",
                obs_time_period="2003-12", obs_value=None,
            ),
        ],
    }
    tables = _tables()
    for name, _, path in _discovery_rows():
        fixture = tmp_path / f"{name}.csv"
        fixture.write_text("\n".join(fixtures[name]) + "\n", encoding="utf-8")
        relation = duckdb.connect().execute(path.replace(TABLE_URLS[name], str(fixture)))
        columns = [column[0] for column in relation.description]
        rows = relation.fetchall()
        # Every columns_hint key is a real facade column (the canary checks them), in order.
        assert columns == list(tables[name]["columns_hint"])
        records = [dict(zip(columns, row)) for row in rows]
        assert all(record["unit"] == "$ millions" for record in records)
        assert all(str(record["updated"]).startswith("2026-12-") for record in records)
        if name == "country_monthly":
            assert [(r["region"], r["partner"], r["flow"], r["period"], r["value"], r["series_id"]) for r in records] == [
                ("North America", "U.S.A.", "Exports| Total", "2025-07", 1524.7, 95),
                ("North America", "U.S.A.", "Imports| Total", "2025-07", 874.2, 96),
                ("North America", "Canada", "Exports| Total", "2026-11", 56.0, 51530),
            ]
        elif name == "commodity_partner_monthly":
            assert [(r["flow"], r["hs_section_code"], r["partner"], r["value"]) for r in records] == [
                ("EXPORTS", 16, "USA", 541.2),
                ("EXPORTS", 16, "United Arab Emirates", 12.5),
            ]
            assert records[0]["hs_section"].startswith("XVI. Machinery| ")
        else:
            assert [(r["aggregate"], r["data_type"], r["period"], r["value"]) for r in records] == [
                ("Total", "Original Data (In US$)", "2025-07", 4232.9),
                ("Total Excl.Ships| Aircraft and Diamonds", "Seasonal Adjusted Data (In US$)", "2003-12", None),
            ]
