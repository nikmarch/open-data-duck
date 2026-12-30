from __future__ import annotations

import json
import re
from datetime import date
from math import prod
from pathlib import Path

import duckdb

from odd.registry import load_registry


SOURCE_ID = "statfin.rents-dwellings"
NAMESPACE = "odd.statfin_rents_dwellings.latest"
BASE_URL = "https://pxdata.stat.fi/PxWeb/api/v1/en/StatFin/"
RENTS, QUARTILES, TENURE, BUILDING = (
    "rents_quarterly",
    "rent_distribution_large_cities",
    "households_by_tenure",
    "homebuilding_monthly",
)
# table id -> (PxWeb table, number of codes per PxWeb dimension on 2026-12-30)
TABLES = {
    RENTS: (
        "asvu/15fa.px",
        {"alue_44_20260101": 85, "rahoitus_2_20260101": 3, "huoneluku_5_20260101": 4, "timeperiod_q": 7},
    ),
    QUARTILES: ("asvu/15fc.px", {"alue_44_20260101": 49, "huoneluku_5_20260101": 3, "timeperiod_q": 7}),
    TENURE: (
        "asku/15gn.px",
        {
            "alue_23_20260101": 309,
            "hallintaperuste_14_20120101": 7,
            "talotyyppi_4_20210101": 5,
            "huoneiden_lkm_4_20161108": 6,
            "timeperiod_y": 21,
        },
    ),
    BUILDING: (
        "raku/156f.px",
        {"rakennusvaihe_1_20250101": 3, "alue_23_20260101": 20, "timeperiod_m": 382, "rakennus_6_20180101": 24},
    ),
}
# PxWeb returns measures in the order of the cube, whatever the order in the query.
MEASURES = {
    RENTS: {
        "asvu2025": "rent_index",
        "asvu2025_nm": "rent_index_qoq_pct",
        "asvu2025_vm": "rent_index_yoy_pct",
        "asvu_keskineliovuokra": "rent_eur_per_m2",
        "asvu_keskineliovuokra_lkm": "rent_observations",
        "asvu_keskineliovuokra_u": "new_tenancy_rent_eur_per_m2",
        "asvu_keskineliovuokra_u_lkm": "new_tenancy_observations",
    },
    QUARTILES: {
        "asvu_q1": "rent_lower_quartile_eur",
        "asvu_mediaani": "rent_median_eur",
        "asvu_q3": "rent_upper_quartile_eur",
        "asvu_jakauma_lkm": "rent_observations",
    },
    TENURE: {"asku-Lkm": "households", "asku-asuntovaestoa": "residents"},
    BUILDING: {"raku-uusiAsuntoLkm": "new_dwellings"},
}
# Dimensions the facade reads only in part.
FIXED = {
    TENURE: {"talotyyppi_4_20210101": ["SSS"], "huoneiden_lkm_4_20161108": ["SSS"]},
    BUILDING: {"rakennus_6_20180101": ["SSS", "01", "011", "012", "013", "014"]},
}
SPLIT = {
    RENTS: ("rahoitus_2_20260101", [["SSS"], ["1"], ["2"]]),
    BUILDING: ("rakennusvaihe_1_20250101", [["1"], ["2"], ["3"]]),
}
MAX_CELLS = 120_000
POST = r"open_data_pxweb_v1_post\(\s*'([^']+)',\s*'(\{.*?\})'\s*\)"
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


def _posts(sql: str) -> list[tuple[str, dict[str, dict]]]:
    return [
        (url, {item["code"]: item["selection"] for item in json.loads(body)["query"]})
        for url, body in re.findall(POST, sql, re.S)
    ]


def _run_offline(table_id: str, tmp_path: Path, labels: dict[str, dict[str, str]], rows: str) -> list[dict]:
    """Run the real facade SQL on local metadata and rows; only the first POST returns rows."""
    metadata = tmp_path / "metadata.json"
    variables = [{"code": code, "values": list(names), "valueTexts": list(names.values())} for code, names in labels.items()]
    metadata.write_text(json.dumps({"title": "t", "variables": variables}), encoding="utf-8")
    sql = _facades()[table_id].replace(f"read_text('{BASE_URL}{TABLES[table_id][0]}'", f"read_text('{metadata}'")
    first = iter([f"(VALUES {rows})"])
    sql = re.sub(POST, lambda _: next(first, f"(SELECT * FROM (VALUES {rows}) LIMIT 0)"), sql, flags=re.S)
    assert "https://" not in sql
    result = duckdb.connect().sql(sql)
    columns = [column[0] for column in result.description]
    hints = _tables()[table_id]["columns_hint"]
    assert columns == list(hints)
    for name, column_type in zip(columns, result.types, strict=True):
        assert f"({column_type}" in hints[name]
    return [dict(zip(columns, row, strict=True)) for row in result.fetchall()]


def test_statfin_rents_dwellings_is_a_cc_by_pxweb_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["categories"] == ["property-housing"]
    assert source["geography"] == [{"level": "country", "code": "FI"}]
    assert source["license_url"] == "https://stat.fi/org/lainsaadanto/copyright_en.html"
    assert "CC BY 4.0" in source["attribution"]
    assert all(Path(px_table).stem in source["attribution"] for px_table, _ in TABLES.values())
    assert [table["ref"] for table in source["tables"]] == [f"{NAMESPACE}.{name}" for name in TABLES]


def test_statfin_rents_dwellings_posts_cover_every_period_under_the_cell_cap() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]
    assert not set(re.findall(r"[a-z0-9_]+", discover_sql.lower())) & BLOCKED_TOKENS
    assert discover_sql.count(";") == 1

    # Room for new periods in one POST: quarters until 2037Q2, years until 2031, months for decades.
    room = {RENTS: 50, QUARTILES: 200, TENURE: 27, BUILDING: 1000}
    for name, sql in _facades().items():
        px_table, sizes = TABLES[name]
        assert set(re.findall(r"https://[^']+", sql)) == {BASE_URL + px_table}
        split_code, pieces = SPLIT.get(name, (None, [None]))
        posts = _posts(sql)
        assert [selections[split_code]["values"] for _, selections in posts if split_code] == (pieces if split_code else [])
        assert len(posts) == len(pieces)
        for _, selections in posts:
            # A dimension left out of the query is collapsed or missing in the result.
            assert list(selections) == [*sizes, "contentscode"]
            assert selections["contentscode"]["values"] == list(MEASURES[name])
            counts = {}
            for code, selection in selections.items():
                if code.startswith("timeperiod"):
                    assert selection == {"filter": "all", "values": ["*"]}
                    assert sizes[code] < room[name]
                    counts[code] = room[name]
                elif selection["filter"] == "all":
                    counts[code] = sizes[code]
                else:
                    assert code in (split_code, "contentscode") or selection["values"] == FIXED[name][code]
                    counts[code] = len(selection["values"])
            assert prod(counts.values()) <= MAX_CELLS


def test_statfin_rents_facade_adds_labels_and_area_levels(tmp_path: Path) -> None:
    levels = {
        "SSS": "country",
        "pks": "combined area",
        "MK01": "region",
        "091": "municipality",
        "091_1": "part of a municipality",
    }
    labels = {
        "alue_44_20260101": {code: f"{code} name " for code in levels},
        "rahoitus_2_20260101": {"1": "Non-subsidised"},
        "huoneluku_5_20260101": {"1": "One-room flat"},
    }
    values = ", ".join(f"{value}::DOUBLE" for value in range(7))
    rows = ", ".join(f"('{code}', '1', '1', '2026Q3', {values})" for code in [*levels, "999"])
    result = {row["area_code"]: row for row in _run_offline(RENTS, tmp_path, labels, rows)}

    assert {code: result[code]["area_level"] for code in levels} == levels
    # The same code '1' gets the label of its own dimension.
    helsinki = result["091"]
    assert (helsinki["area"], helsinki["funding"], helsinki["rooms"]) == ("091 name", "Non-subsidised", "One-room flat")
    assert [helsinki[column] for column in MEASURES[RENTS].values()] == [float(value) for value in range(7)]
    # A code that is missing in the metadata stays visible, with a NULL label.
    assert result["999"]["area"] is None


def test_statfin_quartiles_facade_names_measures_in_cube_order(tmp_path: Path) -> None:
    [row] = _run_offline(
        QUARTILES,
        tmp_path,
        {"alue_44_20260101": {"091": "Helsinki"}, "huoneluku_5_20260101": {"2": "Two-room flat"}},
        "('091', '2', '2026Q3', 849::DOUBLE, 950::DOUBLE, 1100::DOUBLE, 16450::DOUBLE)",
    )
    assert tuple(row.values()) == ("091", "Helsinki", "municipality", "2", "Two-room flat", "2026Q3", 849, 950, 1100, 16450)


def test_statfin_tenure_facade_hides_the_fixed_totals(tmp_path: Path) -> None:
    rows = _run_offline(
        TENURE,
        tmp_path,
        {
            "alue_23_20260101": {"SSS": "WHOLE COUNTRY", "KU091": "Helsinki"},
            "hallintaperuste_14_20120101": {"3-5": "All rented dwellings"},
        },
        "('SSS', '3-5', 'SSS', 'SSS', '2025', 2::DOUBLE, 3::DOUBLE), ('KU091', '3-5', 'SSS', 'SSS', '2025', 1::DOUBLE, 2::DOUBLE)",
    )
    assert sorted(tuple(row.values()) for row in rows) == [
        ("KU091", "Helsinki", "municipality", "3-5", "All rented dwellings", 2025, 1, 2),
        ("SSS", "WHOLE COUNTRY", "country", "3-5", "All rented dwellings", 2025, 2, 3),
    ]


def test_statfin_homebuilding_facade_returns_dates(tmp_path: Path) -> None:
    [row] = _run_offline(
        BUILDING,
        tmp_path,
        {
            "rakennusvaihe_1_20250101": {"1": "Construction actions with building permit"},
            "alue_23_20260101": {"MK01": "MK01 Uusimaa"},
            "rakennus_6_20180101": {"012": "012 Blocks of flats"},
        },
        "('1', 'MK01', '2026M10', '012', 7::DOUBLE)",
    )
    assert (row["month"], row["area_level"], row["new_dwellings"]) == (date(2026, 10, 1), "region", 7)
    assert (row["stage"], row["building_class"]) == ("Construction actions with building permit", "012 Blocks of flats")


def test_statfin_rents_dwellings_validation_pairs_select_the_same_slice() -> None:
    for name, table in _tables().items():
        px_table, sizes = TABLES[name]
        [validation] = table["validations"]
        direct_sql, odd_sql = validation["direct_sql"], validation["odd_sql"]
        assert validation["id"] == table["ref"]
        assert validation["compare"] == "exact"
        assert f"FROM {table['ref']}\n" in odd_sql

        [(url, selections)] = _posts(direct_sql)
        assert url == BASE_URL + px_table
        assert list(selections) == [*sizes, "contentscode"]
        for code, column in MEASURES[name].items():
            assert f'd."{code}" AS {column}' in direct_sql
        compared = []
        rows = 1
        for code in sizes:
            values = selections[code]["values"]
            column = re.search(rf'd\."{code}"[^\n]*? AS (?:(?:INTEGER|DATE)\) AS )?(\w+),?\n', direct_sql)
            if column is None:
                # The facade has no column for a dimension it reads only as a total.
                assert values == FIXED[name][code] == ["SSS"]
                continue
            listed = re.search(rf"\b{column[1]} IN \(([^)]*)\)", odd_sql)
            assert listed is not None
            expected = [f"{value.replace('M', '-')}-01" for value in values] if column[1] == "month" else values
            assert re.findall(r"[\w-]+", listed[1].replace("DATE ", "")) == expected
            compared.append(column[1])
            rows *= len(values)
        assert compared == validation["order_by"]
        assert validation["limit"] == rows
        assert direct_sql[direct_sql.index("ORDER BY") :] == odd_sql[odd_sql.index("ORDER BY") :]


def test_statfin_rents_dwellings_warns_about_its_traps() -> None:
    traps = {
        RENTS: ("not a price index", "starts in 2025Q1", "only for funding_code '1'", "fewer than 20 observations"),
        QUARTILES: ("Do not mix them", "cannot be summed or averaged", "Espoo and Kauniainen"),
        TENURE: ("Tenure codes overlap", "Breaks in the series", "Only occupied dwellings count"),
        BUILDING: ("never add them", "Totals are rows too", "24 months are estimates", "not seasonally adjusted"),
    }
    for name, table in _tables().items():
        assert table["rows_estimate"] > 0
        warnings = "\n".join(table["warnings"])
        for trap in (*traps[name], "Area codes differ between the tables", "120,000 cells"):
            assert trap in warnings
