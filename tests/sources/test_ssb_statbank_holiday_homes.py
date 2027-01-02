from __future__ import annotations

import json
import re
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import duckdb

from odd.registry import load_registry


SOURCE_ID = "ssb.statbank.holiday-homes"
NAMESPACE = "odd.ssb_statbank.latest"
API = "https://data.ssb.no/api/pxwebapi/v2/tables/"
# table id -> (SSB table, SSB measures in CSV order)
TABLES = {
    "holiday_home_stock": ("05467", ["Fribygg", "FribyggKm"]),
    "holiday_home_sales_yearly": (
        "11694",
        ["Omsetninger", "Kjopesum", "OmsetningerHjemmel", "KjopesumHjemmel", "OmsetningFest", "KjopesumFest"],
    ),
    "holiday_home_sales_quarterly": (
        "09332",
        ["Omsetninger", "Kjopesum", "KjopOms", "OmsetningerHjemmel", "KjopesumHjemmel", "KjopOmsHjemmel", "OmsetningFest", "KjopesumFest", "KjopOmsFest"],
    ),
    "holiday_home_building": ("13633", ["AntIgangFritid", "AntIgangFrid2", "AntFullFritid", "AntFullFritid2"]),
}
# Words the native source SQL policy rejects, also inside string literals.
BLOCKED_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
}  # fmt: skip


def _source() -> dict:
    registry = load_registry(Path("registry/sources.yml"))
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _tables() -> dict[str, dict]:
    return {table["id"]: table for table in _source()["tables"]}


def _facades() -> dict[str, str]:
    rows = duckdb.connect().execute(_source()["discovery"]["discover_sql"]).fetchall()
    assert [(name, reader) for name, reader, _ in rows] == [(name, "sql") for name in TABLES]
    return {name: sql for name, _, sql in rows}


def _urls(sql: str) -> list[str]:
    return re.findall(r"'(https://[^']+)'", sql)


def _selection(url: str) -> dict[str, str]:
    query = parse_qs(urlsplit(url).query)
    return {key[len("valueCodes[") : -1]: value for key, [value] in query.items() if key.startswith("valueCodes[")}


def _run_offline(tmp_path: Path, table_id: str, regions: dict[str, str], rows: list[str]) -> list[dict]:
    """Run the real facade SQL on a local metadata file and a local CSV file."""
    sql = _facades()[table_id]
    metadata_url, data_url = _urls(sql)
    _, measures = TABLES[table_id]
    metadata = tmp_path / f"{table_id}.json"
    metadata.write_text(json.dumps({"dimension": {"Region": {"category": {"label": regions}}}}, ensure_ascii=False), encoding="utf-8")
    data = tmp_path / f"{table_id}.csv"
    header = ",".join(f'"{name}"' for name in ["Region", "Tid", *measures])
    data.write_bytes("\r\n".join([header, *rows, ""]).encode())
    sql = sql.replace(metadata_url, str(metadata)).replace(f"'{data_url}'", f"'{data}'")
    result = duckdb.connect().sql(f"SELECT * FROM ({sql}) ORDER BY ALL")
    columns = [column[0] for column in result.description]
    hints = _tables()[table_id]["columns_hint"]
    assert columns == list(hints)
    for name, column_type in zip(columns, result.types, strict=True):
        assert f"({column_type}" in hints[name]
    return [dict(zip(columns, row, strict=True)) for row in result.fetchall()]


def test_ssb_holiday_homes_is_a_cc_by_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["categories"] == ["property-housing"]
    assert source["geography"] == [{"level": "country", "code": "NO"}]
    assert source["license_url"] == "https://www.ssb.no/en/diverse/lisens"
    assert "CC BY 4.0" in source["attribution"]
    assert all(ssb_table in source["attribution"] for ssb_table, _ in TABLES.values())
    assert source["discovery"]["namespace"] == NAMESPACE
    assert {name: table["ref"] for name, table in _tables().items()} == {name: f"{NAMESPACE}.{name}" for name in TABLES}


def test_ssb_holiday_homes_refs_do_not_clash_with_other_ssb_sources() -> None:
    refs = [
        table["ref"]
        for source in load_registry(Path("registry/sources.yml"))["sources"]
        if source.get("discovery", {}).get("namespace") == NAMESPACE
        for table in source["tables"]
    ]
    assert len(refs) == len(set(refs))


def test_ssb_holiday_homes_facades_request_the_whole_table() -> None:
    discover_sql = _source()["discovery"]["discover_sql"].rstrip().removesuffix(";")
    assert ";" not in discover_sql
    assert not set(re.findall(r"[a-z0-9_]+", discover_sql.lower())) & BLOCKED_TOKENS

    for name, sql in _facades().items():
        ssb_table, _ = TABLES[name]
        metadata_url, data_url = _urls(sql)
        assert metadata_url == f"{API}{ssb_table}/metadata?lang=en"
        assert data_url.startswith(f"{API}{ssb_table}/data?")
        # A literal * makes DuckDB treat the URL as a glob.
        assert not set(data_url) & set("*[]")
        # The CSV columns are renamed by position, so stub fixes their order.
        assert parse_qs(urlsplit(data_url).query)["stub"] == ["Region,Tid"]
        assert _selection(data_url) == dict.fromkeys(["Region", "Tid", "ContentsCode"], "*")


def test_ssb_holiday_home_stock_facade_separates_area_levels_and_keeps_zeros(tmp_path: Path) -> None:
    levels = {"0": "country", "34": "county", "3421": "municipality", "0716u": "municipality"}
    rows = _run_offline(
        tmp_path,
        "holiday_home_stock",
        {code: f"Area {code}" for code in levels},
        [
            '"0","2026",452150,1.49',
            '"34","1998",0,0.00',
            '"3421","2026",7063,2.40',
            '"0716u","1998",0,0.00',
            # Svalbard has no density published in some years.
            '"21","2020",202,..',
        ],
    )

    assert {row["region_code"]: row["area_level"] for row in rows} == {**levels, "21": "county"}
    assert {(row["region"], row["year"], row["holiday_homes"], row["holiday_homes_per_km2"]) for row in rows} == {
        ("Area 0", 2026, 452150, 1.49),
        # A code that is missing in the metadata stays visible without a label.
        (None, 2020, 202, None),
        ("Area 34", 1998, 0, 0.0),
        ("Area 3421", 2026, 7063, 2.4),
        ("Area 0716u", 1998, 0, 0.0),
    }


def test_ssb_holiday_home_sales_yearly_facade_adds_average_and_reads_confidential_as_null(tmp_path: Path) -> None:
    rows = _run_offline(
        tmp_path,
        "holiday_home_sales_yearly",
        {"0": "The whole country", "34": "Innlandet", "03+32": "Oslo and Akershus", "02-03": "Oslo and Akershus (-2019)", "3209": "Vestby"},
        [
            '"0","2025",11358,30877779,8947,25283903,2411,5593877',
            '"34","2007",0,0,0,0,0,0',
            '"03+32","2025",423,1000,400,900,23,100',
            '"02-03","2007",517,1000,400,900,117,100',
            '"3209","2024",:,:,:,:,:,:',
            '"3209","2025",7,17955,:,:,:,:',
        ],
    )

    assert {row["region_code"]: row["area_level"] for row in rows} == {
        "0": "country", "34": "county", "03+32": "county_group", "02-03": "county_group", "3209": "municipality",
    }  # fmt: skip
    by_key = {(row["region_code"], row["year"]): row for row in rows}
    assert by_key[("0", 2025)]["average_price_nok_thousand"] == 2719
    assert by_key[("34", 2007)]["average_price_nok_thousand"] is None
    assert by_key[("3209", 2024)]["transfers"] is None
    assert by_key[("3209", 2024)]["average_price_nok_thousand"] is None
    assert (by_key[("3209", 2025)]["transfers"], by_key[("3209", 2025)]["average_price_nok_thousand"]) == (7, 2565)
    assert by_key[("3209", 2025)]["transfers_freehold"] is None
    assert tuple(by_key[("0", 2025)].values())[-4:] == (8947, 25283903, 2411, 5593877)


def test_ssb_holiday_home_sales_quarterly_facade_reads_nil_as_zero_and_adds_year(tmp_path: Path) -> None:
    rows = _run_offline(
        tmp_path,
        "holiday_home_sales_quarterly",
        {"0": "The whole country", "19": "Troms (-2019)", "03+30": "Oslo and Viken (2020-2023)"},
        [
            '"0","2026K3",3122,7959,2549,2508,6726,2682,614,1233,2008',
            '"19","2000K1",34,6,163,34,6,163,-,-,-',
            '"19","2001K1",33,7,204,31,7,213,2,-,60',
            '"03+30","2020K1",610,1500,2459,500,1300,2600,110,200,1818',
        ],
    )

    assert {row["region_code"]: row["area_level"] for row in rows} == {"0": "country", "19": "county", "03+30": "county_group"}
    assert {row["quarter"]: row["year"] for row in rows} == {"2026K3": 2026, "2000K1": 2000, "2001K1": 2001, "2020K1": 2020}
    by_key = {(row["region_code"], row["quarter"]): row for row in rows}
    assert tuple(by_key[("19", "2000K1")].values())[-3:] == (0, 0, None)
    assert tuple(by_key[("19", "2001K1")].values())[-3:] == (2, 0, 60)
    assert tuple(by_key[("0", "2026K3")].values())[-9:] == (3122, 7959, 2549, 2508, 6726, 2682, 614, 1233, 2008)
    assert by_key[("19", "2000K1")]["region"] == "Troms (-2019)"


def test_ssb_holiday_home_building_facade_keeps_unused_codes_null(tmp_path: Path) -> None:
    rows = _run_offline(
        tmp_path,
        "holiday_home_building",
        {"0": "The whole country", "34": "Innlandet", "3421": "Trysil"},
        [
            '"0","2025",1973,100.8,2950,98.9',
            '"34","2010",.,.,.,.',
            '"3421","2025",28,109.7,54,110.0',
            '"3421","2024",0,0.0,0,0.0',
        ],
    )

    assert {row["region_code"]: row["area_level"] for row in rows} == {"0": "country", "34": "county", "3421": "municipality"}
    by_key = {(row["region_code"], row["year"]): row for row in rows}
    assert tuple(by_key[("34", 2010)].values())[-4:] == (None, None, None, None)
    assert tuple(by_key[("3421", 2024)].values())[-4:] == (0, 0.0, 0, 0.0)
    assert tuple(by_key[("0", 2025)].values())[-4:] == (1973, 100.8, 2950, 98.9)


def test_ssb_holiday_homes_validation_pairs_select_the_same_slice() -> None:
    for name, table in _tables().items():
        ssb_table, _ = TABLES[name]
        [validation] = table["validations"]
        direct_sql, odd_sql = validation["direct_sql"], validation["odd_sql"]
        assert validation["id"] == table["ref"]
        assert validation["compare"] == "exact"
        assert f"FROM {table['ref']}\n" in odd_sql

        [url] = _urls(direct_sql)
        assert url.startswith(f"{API}{ssb_table}/data?")
        selection = _selection(url)
        assert selection.pop("ContentsCode") == "*"
        assert list(selection) == ["Region", "Tid"]
        rows = 1
        for dimension, column in zip(["Region", "Tid"], validation["order_by"], strict=True):
            values = selection[dimension].split(",")
            rows *= len(values)
            assert f"{dimension} AS {column}" in direct_sql
            quoted = values if column == "year" else [f"'{value}'" for value in values]
            assert f"{column} IN ({', '.join(quoted)})" in odd_sql
        assert validation["limit"] == rows
        assert direct_sql[direct_sql.index("ORDER BY") :] == odd_sql[odd_sql.index("ORDER BY") :]


def test_ssb_holiday_homes_warns_about_its_traps() -> None:
    traps = {
        "holiday_home_stock": ("counted three times", "has 0, not NULL", "not in the country total from 2022", "buildings, not owners"),
        "holiday_home_sales_yearly": ("Prices are in NOK 1,000", "Filter area_level", "has 0, not NULL", "withholds the number", "not a price index"),
        "holiday_home_sales_quarterly": ("NOK million and average prices in NOK 1,000", "preliminary", "no municipality rows", "has 0, not NULL", "'-' for nil"),
        "holiday_home_building": ("counted three times", "has NULL here, not 0", "Averages cannot be summed"),
    }
    for name, table in _tables().items():
        assert table["rows_estimate"] > 0
        warnings = "\n".join(table["warnings"])
        for trap in (*traps[name], "30 requests per minute"):
            assert trap in warnings
