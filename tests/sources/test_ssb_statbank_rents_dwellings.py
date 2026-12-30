from __future__ import annotations

import json
import re
from datetime import date
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import duckdb

from odd.registry import load_registry


SOURCE_ID = "ssb.statbank.rents-dwellings"
NAMESPACE = "odd.ssb_statbank.latest"
API = "https://data.ssb.no/api/pxwebapi/v2/tables/"
# table id -> (SSB table, SSB dimensions in the order of the key columns, SSB measures)
TABLES = {
    "rents": ("09895", ["Soner2", "AntRom", "Tid"], ["Husleie", "Husleiear"]),
    "dwelling_stock": ("06265", ["Region", "BygnType", "Tid"], ["Boliger"]),
    "homebuilding_monthly": (
        "03723",
        ["Region", "Byggeareal", "Tid"],
        ["BoligIgang", "BoligIArbeid", "BoligerFullf", "Bruksarealgang", "BrukAreaUndArbeid", "BruksarealFullf"],
    ),
}
MONTH_PARTS = ["200*", "201*", "from(2020M01)"]
SSB_MAX_CELLS = 800_000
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


def _run_offline(tmp_path: Path, table_id: str, labels: dict[str, dict[str, str]], parts: list[list[str]]) -> list[dict]:
    """Run the real facade SQL on a local metadata file and local CSV files, one per data request."""
    sql = _facades()[table_id]
    metadata_url, *data_urls = _urls(sql)
    _, dimensions, measures = TABLES[table_id]
    metadata = tmp_path / f"{table_id}.json"
    dimension = {name: {"category": {"label": names}} for name, names in labels.items()}
    metadata.write_text(json.dumps({"dimension": dimension}, ensure_ascii=False), encoding="utf-8")
    sql = sql.replace(metadata_url, str(metadata))
    header = ",".join(f'"{name}"' for name in [*dimensions, *measures])
    for index, (url, rows) in enumerate(zip(data_urls, parts, strict=True)):
        data = tmp_path / f"{table_id}_{index}.csv"
        data.write_bytes("\r\n".join([header, *rows, ""]).encode())
        sql = sql.replace(f"'{url}'", f"'{data}'")
    result = duckdb.connect().sql(f"SELECT * FROM ({sql}) ORDER BY ALL")
    columns = [column[0] for column in result.description]
    hints = _tables()[table_id]["columns_hint"]
    assert columns == list(hints)
    for name, column_type in zip(columns, result.types, strict=True):
        assert f"({column_type}" in hints[name]
    return [dict(zip(columns, row, strict=True)) for row in result.fetchall()]


def test_ssb_rents_dwellings_is_a_cc_by_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["categories"] == ["property-housing"]
    assert source["geography"] == [{"level": "country", "code": "NO"}]
    assert source["license_url"] == "https://www.ssb.no/en/diverse/lisens"
    assert "CC BY 4.0" in source["attribution"]
    assert all(ssb_table in source["attribution"] for ssb_table, _, _ in TABLES.values())
    assert source["discovery"]["namespace"] == NAMESPACE
    assert {name: table["ref"] for name, table in _tables().items()} == {name: f"{NAMESPACE}.{name}" for name in TABLES}


def test_ssb_rents_dwellings_refs_do_not_clash_with_other_ssb_sources() -> None:
    refs = [
        table["ref"]
        for source in load_registry(Path("registry/sources.yml"))["sources"]
        if source.get("discovery", {}).get("namespace") == NAMESPACE
        for table in source["tables"]
    ]
    assert len(refs) == len(set(refs))


def test_ssb_rents_dwellings_facades_request_the_whole_table() -> None:
    discover_sql = _source()["discovery"]["discover_sql"].rstrip().removesuffix(";")
    assert ";" not in discover_sql
    assert not set(re.findall(r"[a-z0-9_]+", discover_sql.lower())) & BLOCKED_TOKENS

    for name, sql in _facades().items():
        ssb_table, dimensions, _ = TABLES[name]
        metadata_url, *data_urls = _urls(sql)
        assert metadata_url == f"{API}{ssb_table}/metadata?lang=en"
        periods = []
        for url in data_urls:
            assert url.startswith(f"{API}{ssb_table}/data?")
            # A literal * makes DuckDB treat the URL as a glob.
            assert not set(url) & set("*[]")
            # The CSV columns are renamed by position, so stub fixes their order.
            assert parse_qs(urlsplit(url).query)["stub"] == [",".join(dimensions)]
            selection = _selection(url)
            periods.append(selection.pop("Tid"))
            assert selection == dict.fromkeys([*dimensions[:-1], "ContentsCode"], "*")
        assert periods == (MONTH_PARTS if name == "homebuilding_monthly" else ["*"])


def test_ssb_homebuilding_requests_stay_below_the_cell_cap() -> None:
    cells_per_month = 42 * 22 * 6
    assert cells_per_month * 323 > SSB_MAX_CELLS
    assert cells_per_month * 120 < SSB_MAX_CELLS
    # The open-ended part has room for 2020-2031.
    assert cells_per_month * 144 < SSB_MAX_CELLS < cells_per_month * 145


def test_ssb_rents_facade_labels_zones_and_keeps_unpublished_rents_null(tmp_path: Path) -> None:
    labels = {
        "Soner2": {"00": "The whole country", "05": "Stavanger municipality"},
        "AntRom": {"1": "1 room", "5+": "5 rooms or more"},
    }
    rows = _run_offline(tmp_path, "rents", labels, [['"00","5+","2026",17600,1860', '"05","1","2026",..,3950', '"99","1","2026",1,2']])

    assert [tuple(row.values()) for row in rows] == [
        ("00", "The whole country", "5+", "5 rooms or more", 2026, 17600, 1860),
        ("05", "Stavanger municipality", "1", "1 room", 2026, None, 3950),
        # A code that is missing in the metadata stays visible without a label.
        ("99", None, "1", "1 room", 2026, 1, 2),
    ]


def test_ssb_dwelling_stock_facade_separates_area_levels(tmp_path: Path) -> None:
    levels = {"0": "country", "03": "county", "0301": "municipality", "0716u": "municipality"}
    rows = _run_offline(
        tmp_path,
        "dwelling_stock",
        {"Region": {code: f"Area {code}" for code in levels}, "BygnType": {"999": "Other building"}},
        [[f'"{code}","999","2026",7' for code in levels]],
    )

    assert {row["region_code"]: row["area_level"] for row in rows} == levels
    assert {(row["region"], row["building_type"], row["dwellings"]) for row in rows} == {
        (f"Area {code}", "Other building", 7) for code in levels
    }


def test_ssb_homebuilding_facade_joins_parts_and_groups_building_types(tmp_path: Path) -> None:
    groups = {
        "_T": "Total",
        "000": "Other building",
        "111": "Detached house",
        "124": "House with 2 dwellings",
        "136": "Row house, linked house and house with 3 dwellings or more",
        "146": "Multi-dwelling building",
        "159": "Residence for communities",
    }
    labels = {
        "Region": {"0": "The whole country", "11": "Rogaland"},
        # SSB indents the labels with a space.
        "Byggeareal": {code: "Total" if code == "_T" else f" Type {code}" for code in groups},
    }
    rows = _run_offline(
        tmp_path,
        "homebuilding_monthly",
        labels,
        [
            ['"11","000","2009M06",0,207,0,-275,17613,0'],
            ['"0","_T","2012M12",1,2,3,4,5,6'],
            [f'"0","{code}","2026M11",1,2,3,4,5,6' for code in groups],
        ],
    )

    latest = [row for row in rows if row["month"] == date(2026, 11, 1)]
    assert {row["building_type_code"]: row["building_group"] for row in latest} == groups
    assert {row["building_type"] for row in latest} == {"Total", *(f"Type {code}" for code in groups if code != "_T")}
    assert {row["month"] for row in rows} == {date(2009, 6, 1), date(2012, 12, 1), date(2026, 11, 1)}
    [county] = [row for row in rows if row["area_level"] == "county"]
    assert (county["region"], county["dwellings_under_construction"], county["floor_area_permitted_m2"]) == ("Rogaland", 207, -275)
    assert tuple(latest[0].values())[-6:] == (1, 2, 3, 4, 5, 6)


def test_ssb_rents_dwellings_validation_pairs_select_the_same_slice() -> None:
    for name, table in _tables().items():
        ssb_table, dimensions, _ = TABLES[name]
        [validation] = table["validations"]
        direct_sql, odd_sql = validation["direct_sql"], validation["odd_sql"]
        assert validation["id"] == table["ref"]
        assert validation["compare"] == "exact"
        assert f"FROM {table['ref']}\n" in odd_sql

        [url] = _urls(direct_sql)
        assert url.startswith(f"{API}{ssb_table}/data?")
        selection = _selection(url)
        assert selection.pop("ContentsCode") == "*"
        assert list(selection) == dimensions
        rows = 1
        for dimension, column in zip(dimensions, validation["order_by"], strict=True):
            values = selection[dimension].split(",")
            rows *= len(values)
            if column == "month":
                quoted = [f"DATE '{value.replace('M', '-')}-01'" for value in values]
            else:
                assert f"{dimension} AS {column}" in direct_sql
                quoted = values if column == "year" else [f"'{value}'" for value in values]
            assert f"{column} IN ({', '.join(quoted)})" in odd_sql
        assert validation["limit"] == rows
        assert direct_sql[direct_sql.index("ORDER BY") :] == odd_sql[odd_sql.index("ORDER BY") :]


def test_ssb_rents_dwellings_warns_about_its_traps() -> None:
    traps = {
        "rents": ("is per month and", "not rent growth", "Do not average zones", "too uncertain to publish"),
        "dwelling_stock": ("counted three times", "The 2006 county rows", "has 0, not NULL", "Empty homes are counted"),
        "homebuilding_monthly": ("Totals are rows too", "Never sum the under_construction", "has 0, not NULL", "not seasonally adjusted"),
    }
    for name, table in _tables().items():
        assert table["rows_estimate"] > 0
        warnings = "\n".join(table["warnings"])
        for trap in (*traps[name], "30 requests per minute"):
            assert trap in warnings
