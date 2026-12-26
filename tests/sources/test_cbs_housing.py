from __future__ import annotations

import re
from pathlib import Path

import duckdb

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "cbs.housing"
NAMESPACE = "odd.cbs.latest"
BASE_URL = "https://opendata.cbs.nl/ODataApi/odata"
YEARS_2020S = "$filter=substring(Periods,0,3)%20eq%20%27202%27"
TABLE_URLS = {
    "house_price_index_monthly": f"{BASE_URL}/85773ENG/TypedDataSet?$format=json",
    "house_price_index_region_quarterly": f"{BASE_URL}/85792ENG/TypedDataSet?$format=json",
    "house_price_index_corop_quarterly": f"{BASE_URL}/85819ENG/TypedDataSet?$format=json",
    "average_price_municipality_annual": f"{BASE_URL}/83625ENG/TypedDataSet?$format=json&{YEARS_2020S}",
    "housing_regions": f"{BASE_URL}/83625ENG/Regions?$format=json",
}
COROP_REGIONS_URL = f"{BASE_URL}/85819ENG/Regions?$format=json"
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


def test_cbs_housing_is_a_cc_by_get_only_odata_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert "CC BY 4.0" in source["attribution"]
    assert "Kadaster" in source["attribution"]
    for table_code in ("85773ENG", "85792ENG", "85819ENG", "83625ENG"):
        assert table_code in source["attribution"]
    assert "creativecommons.org/licenses/by/4.0" in source["license_url"]
    # Shares the odd.cbs.latest namespace with cbs.trade, so table names must not collide.
    assert source["discovery"]["namespace"] == NAMESPACE
    assert [table["id"] for table in source["tables"]] == list(TABLE_URLS)
    for legacy_field in ("duckdb", "description", "homepage", "ai", "tags", "topics"):
        assert legacy_field not in source


def test_cbs_housing_does_not_collide_with_cbs_trade_tables() -> None:
    registry = load_registry(REGISTRY_PATH)
    cbs_refs: dict[str, str] = {}
    for source in registry["sources"]:
        if source.get("discovery", {}).get("namespace") != NAMESPACE:
            continue
        for table in source["tables"]:
            assert table["ref"] not in cbs_refs, f"{table['ref']} defined by both {cbs_refs[table['ref']]} and {source['id']}"
            cbs_refs[table["ref"]] = source["id"]
    assert f"{NAMESPACE}.housing_regions" in cbs_refs
    assert f"{NAMESPACE}.regions" not in cbs_refs


def test_cbs_housing_validation_pairs_download_whole_files_and_use_facades() -> None:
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
        # Fact tables are appended in place upstream, so pin validations to a closed year.
        if table["id"] != "housing_regions":
            assert validation["source_release"] == "2025"
            assert "'2025" in validation["odd_sql"] or "'202" in validation["odd_sql"]


def test_cbs_housing_discovery_is_safe_and_bounded() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]

    tokens = set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower()))
    assert not tokens & BLOCKED_TOKENS
    assert discover_sql.count(";") == 1

    rows = _discovery_rows()
    assert [(name, reader) for name, reader, _ in rows] == [(name, "sql") for name in TABLE_URLS]
    for name, _, path in rows:
        assert f"read_json_auto('{TABLE_URLS[name]}')" in path
        assert ";" not in path
        # Region codes are padded to 6 chars upstream ('NL01  ', 'CR23  ').
        if name != "house_price_index_monthly":
            assert "trim(v." in path
    # 83625ENG is 23,095 rows, above the 10,000-record API cap: the facade must stay filtered.
    municipality_path = dict((name, path) for name, _, path in rows)["average_price_municipality_annual"]
    assert YEARS_2020S in municipality_path
    regions_path = dict((name, path) for name, _, path in rows)["housing_regions"]
    assert f"read_json_auto('{COROP_REGIONS_URL}')" in regions_path
    assert regions_path.count("UNION ALL") == 1


def test_cbs_housing_discovery_paths_flatten_and_trim_odata_fixture(tmp_path: Path) -> None:
    fixtures = {
        "house_price_index_monthly": (
            '{"odata.metadata":"x","value":[{"ID":540,"Periods":"2026MM10","PriceIndexSellingPrices_1":156.7,'
            '"ChangesComparedToThePreviousPeriod_2":0.5,"ChangesComparedToThePreviousYear_3":2.9,"SoldHomes_4":20376,'
            '"ChangesComparedToThePreviousPeriod_5":3.1,"ChangesComparedToThePreviousYear_6":-2.0,'
            '"AveragePurchasePrice_7":508793,"TotalValuePurchasePrices_8":10367.2}]}'
        ),
        "house_price_index_region_quarterly": (
            '{"odata.metadata":"x","value":[{"ID":1,"Regions":"NL01  ","Periods":"2026KW03",'
            '"PriceIndexPurchasePrices_1":156.4,"ChangesComparedToOnePeriodEarlier_2":1.2,'
            '"ChangesComparedToOneYearEarlier_3":3.4,"NumberOfDwellingsSold_4":61510,'
            '"ChangesComparedToOnePeriodEarlier_5":5.0,"ChangesComparedToOneYearEarlier_6":null,'
            '"AveragePurchasePrice_7":502982,"TotalValuePurchasePrices_8":30938.4}]}'
        ),
        "house_price_index_corop_quarterly": (
            '{"odata.metadata":"x","value":[{"ID":1,"Regions":"CR23  ","Periods":"2026KW03","PriceIndex_1":139.0,'
            '"k_95ConfidenceMarginLowerBound_2":137.7,"k_95ConfidenceMarginUpperBound_3":140.2,'
            '"DevelopmentComparedToPreviousPeriod_4":1.3,"DevelopmentComparedToAYearEarlier_5":3.7,'
            '"SoldDwellings_6":5616,"DevelopmentComparedToPreviousPeriod_7":7.6,"DevelopmentComparedToAYearEarlier_8":8.2,'
            '"AveragePurchasePrice_9":631538,"TotalValuePurchasePrices_10":3546.7}]}'
        ),
        "average_price_municipality_annual": (
            '{"odata.metadata":"x","value":[{"ID":1,"Regions":"GM0363","Periods":"2025JJ00","AveragePurchasePrice_1":630621},'
            '{"ID":2,"Regions":"GM0003","Periods":"2025JJ00","AveragePurchasePrice_1":null}]}'
        ),
        "housing_regions": (
            '{"odata.metadata":"x","value":[{"Key":"NL01  ","Title":"The Netherlands","Description":"","CategoryGroupID":null},'
            '{"Key":"PV27  ","Title":"Noord-Holland","Description":"","CategoryGroupID":null},'
            '{"Key":"GM0363","Title":"Amsterdam","Description":"Starting date before 1830","CategoryGroupID":null}]}'
        ),
    }
    corop_fixture = (
        '{"odata.metadata":"x","value":[{"Key":"CR23  ","Title":"Groot-Amsterdam (CR)","Description":"","CategoryGroupID":null}]}'
    )
    tables = {table["id"]: table for table in _source()["tables"]}
    for name, _, path in _discovery_rows():
        fixture = tmp_path / f"{name}.json"
        fixture.write_text(fixtures[name], encoding="utf-8")
        sql = path.replace(TABLE_URLS[name], str(fixture))
        if name == "housing_regions":
            corop = tmp_path / "corop.json"
            corop.write_text(corop_fixture, encoding="utf-8")
            sql = sql.replace(COROP_REGIONS_URL, str(corop))
        relation = duckdb.connect().execute(sql)
        columns = [column[0] for column in relation.description]
        rows = relation.fetchall()
        assert rows
        # Every columns_hint key is a real facade column (the canary checks them).
        assert set(tables[name]["columns_hint"]) == set(columns)
        assert all(column == column.lower() for column in columns)
        records = [dict(zip(columns, row)) for row in rows]
        record = records[0]
        if name == "house_price_index_monthly":
            assert (record["period"], record["price_index"], record["price_yoy_pct"], record["homes_sold"]) == (
                "2026MM10", 156.7, 2.9, 20376,
            )
            assert (record["avg_price_eur"], record["total_value_meur"]) == (508793, 10367.2)
        elif name == "house_price_index_region_quarterly":
            assert record["region"] == "NL01"  # trimmed
            assert (record["price_index"], record["dwellings_sold"], record["sales_yoy_pct"]) == (156.4, 61510, None)
        elif name == "house_price_index_corop_quarterly":
            assert record["region"] == "CR23"
            assert (record["price_index"], record["price_index_ci_lower"], record["price_index_ci_upper"]) == (
                139.0, 137.7, 140.2,
            )
            assert record["avg_price_eur"] == 631538
        elif name == "average_price_municipality_annual":
            assert (record["region"], record["period"], record["avg_price_eur"]) == ("GM0363", "2025JJ00", 630621)
            assert records[1]["avg_price_eur"] is None  # suppressed cell survives as NULL
        else:
            by_region = {r["region"]: r for r in records}
            assert set(by_region) == {"NL01", "PV27", "GM0363", "CR23"}
            assert by_region["NL01"]["region_type"] == "country"
            assert by_region["PV27"]["region_type"] == "province"
            assert by_region["GM0363"]["region_type"] == "municipality"
            assert (by_region["CR23"]["title"], by_region["CR23"]["region_type"]) == ("Groot-Amsterdam (CR)", "corop")


def test_cbs_housing_warnings_cover_api_pitfalls() -> None:
    tables = {table["id"]: table for table in _source()["tables"]}

    monthly = "\n".join(tables["house_price_index_monthly"]["warnings"]).casefold()
    assert "jj00" in monthly
    assert "not a price indicator" in monthly
    assert "2020 = 100" in monthly
    assert "hmlr.ukhpi" in monthly
    region = "\n".join(tables["house_price_index_region_quarterly"]["warnings"]).casefold()
    assert "padded 6-character key" in region
    assert "'nl01  '" in region
    assert "83913ned" in region
    corop = "\n".join(tables["house_price_index_corop_quarterly"]["warnings"]).casefold()
    assert "'cr23  '" in corop
    assert "confidence interval" in corop
    municipality = "\n".join(tables["average_price_municipality_annual"]["warnings"]).casefold()
    assert "fixed bounded" in municipality
    assert "10,000" in municipality
    assert "23,095" in municipality
    assert "null" in municipality
    assert "post-merger" in municipality
    regions = "\n".join(tables["housing_regions"]["warnings"]).casefold()
    assert "cbs.trade" in regions
