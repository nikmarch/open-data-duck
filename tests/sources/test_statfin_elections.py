from __future__ import annotations

import json
import re
from math import prod
from pathlib import Path

import duckdb

from odd.registry import load_registry


SOURCE_ID = "statfin.elections"
NAMESPACE = "odd.statfin_elections.latest"
BASE_URL = "https://pxdata.stat.fi/PXWeb/api/v1/en/StatFin/"
MUNICIPAL, TURNOUT, PARLIAMENT, EUROPEAN, PRESIDENT = (
    "municipal_party_votes",
    "municipal_turnout",
    "parliamentary_party_votes",
    "european_party_votes",
    "presidential_2024_votes",
)
# table id -> (PxWeb table, number of codes per PxWeb dimension on 2026-12-30)
TABLES = {
    MUNICIPAL: ("kvaa/14z7.px", {"timeperiod_y": 13, "kunta_128_20250101": 496, "puolue_6_20250103": 36}),
    TURNOUT: ("kvaa/14z6.px", {"timeperiod_y": 13, "kunta_128_20250101": 496}),
    PARLIAMENT: (
        "evaa/13sw.px",
        {"timeperiod_y": 11, "sukupuoli_9_20180101": 3, "puolue_19_20230101": 42, "kunta_109_20230101": 491},
    ),
    EUROPEAN: (
        "euvaa/14gv.px",
        {"timeperiod_y": 7, "sukupuoli_25_20190101": 3, "kunta_117_20240101": 480, "puolue_22_20240101": 34},
    ),
    PRESIDENT: (
        "pvaa/14d5.px",
        {"timeperiod_y": 1, "aanestysalue_27_20231214": 2079, "vaaliehdokas_20_20231222": 11, "vaalitiedot_35_20240101": 2},
    ),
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
    sql = _facades()[table_id].replace(f"read_json('{BASE_URL}{TABLES[table_id][0]}'", f"read_json('{metadata}'")
    first = iter([f"(VALUES {rows})"])
    sql = re.sub(POST, lambda _: next(first, f"(SELECT * FROM (VALUES {rows}) LIMIT 0)"), sql, flags=re.S)
    assert "https://" not in sql
    result = duckdb.connect().execute(sql)
    columns = [column[0] for column in result.description]
    assert columns == list(_tables()[table_id]["columns_hint"])
    return [dict(zip(columns, row, strict=True)) for row in result.fetchall()]


def test_statfin_elections_is_a_cc_by_pxweb_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["categories"] == ["elections"]
    assert source["geography"] == [{"level": "country", "code": "FI"}]
    assert source["license_url"] == "https://stat.fi/org/lainsaadanto/copyright_en.html"
    assert "CC BY 4.0" in source["attribution"]
    assert source["release"]["latest"] == {"method": "static-pxweb-v1-post-query", "url": BASE_URL}
    assert [table["ref"] for table in source["tables"]] == [f"{NAMESPACE}.{name}" for name in TABLES]


def test_statfin_elections_posts_stay_under_the_cell_cap_and_cover_every_election() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]
    assert not set(re.findall(r"[a-z0-9_]+", discover_sql.lower())) & BLOCKED_TOKENS
    assert discover_sql.count(";") == 1

    for name, sql in _facades().items():
        px_table, sizes = TABLES[name]
        # Codes differ between tables, so labels must come from the table being read.
        assert set(re.findall(r"https://[^']+", sql)) == {BASE_URL + px_table}
        years: list[str] = []
        rows = 0
        for _, selections in _posts(sql):
            # A dimension left out of the query is collapsed or missing in the result.
            assert list(selections) == [*sizes, "contentscode"]
            counts = {
                code: sizes[code] if selection["filter"] == "all" else len(selection["values"])
                for code, selection in selections.items()
            }
            assert prod(counts.values()) <= MAX_CELLS
            rows += prod(counts.values()) // counts["contentscode"]
            years += selections["timeperiod_y"]["values"]
        # The whole cube, with the sex of the candidate fixed to the total.
        assert rows == prod(size for code, size in sizes.items() if not code.startswith("sukupuoli"))
        assert len(years) == len(set(years)) == sizes["timeperiod_y"]
        if name in (MUNICIPAL, EUROPEAN):
            assert re.findall(r"\d{4}", _tables()[name]["columns_hint"]["year"]) == years


def test_statfin_elections_adds_labels_and_area_levels(tmp_path: Path) -> None:
    areas = {"SSS": "Mainland Finland", "010000": "01 Helsingfors valkrets", "011091": "091 Helsinki "}
    labels = {"kunta_128_20250101": areas, "puolue_6_20250103": {"SSS": "Total", "01": "KOK"}}
    codes = [*areas, "999999"]
    rows = ", ".join(f"('2025', '{code}', '01', 7::DOUBLE, 1.5::DOUBLE, NULL::DOUBLE)" for code in codes)
    result = {row["area_code"]: row for row in _run_offline(MUNICIPAL, tmp_path, labels, rows)}

    assert [result[code]["area_level"] for code in areas] == ["country", "constituency", "municipality"]
    assert result["011091"] == {
        "year": 2025, "area_code": "011091", "area": "091 Helsinki", "area_level": "municipality",
        "party_code": "01", "party": "KOK", "votes": 7.0, "vote_share_pct": 1.5, "councillors": None,
    }  # fmt: skip
    # A code that is missing in the metadata stays visible, with a NULL label.
    assert result["999999"]["area"] is None


def test_statfin_elections_maps_positional_columns_in_cube_order(tmp_path: Path) -> None:
    # The parliamentary cube has party before area, the European cube has area before party.
    parliament = _run_offline(
        PARLIAMENT,
        tmp_path,
        {"kunta_109_20230101": {"010091": "KU091 Helsinki"}, "puolue_19_20230101": {"01": "SDP"}},
        "('2023', 'SSS', '01', '010091', 81314::DOUBLE)",
    )
    european = _run_offline(
        EUROPEAN,
        tmp_path,
        {
            "kunta_117_20240101": {"00000": "Whole country", "01000": "01 Helsinki constituency"},
            "puolue_22_20240101": {"01": "KOK"},
        },
        "('2024', 'SSS', '00000', '01', 453636::DOUBLE), ('2024', 'SSS', '01000', '01', 74267)",
    )

    assert [(row["area"], row["area_level"], row["party"], row["votes"]) for row in parliament] == [
        ("KU091 Helsinki", "municipality", "SDP", 81314.0)
    ]
    assert [(row["area"], row["area_level"], row["party"]) for row in european] == [
        ("Whole country", "country", "KOK"),
        ("01 Helsinki constituency", "constituency", "KOK"),
    ]


def test_statfin_elections_presidential_levels_reach_polling_districts(tmp_path: Path) -> None:
    levels = {
        "SSS": "country",
        "VP01": "constituency",
        "091": "municipality",
        "01091001A": "polling district",
        "05478001": "polling district",
    }
    labels = {
        "aanestysalue_27_20231214": {code: code for code in levels},
        "vaaliehdokas_20_20231222": {"08": "Alexander Stubb"},
    }
    rows = ", ".join(f"('2024', '{code}', '08', '2', 5::DOUBLE, 51.6::DOUBLE)" for code in levels)
    result = _run_offline(PRESIDENT, tmp_path, labels, rows)

    assert {row["area_code"]: row["area_level"] for row in result} == levels
    assert {(row["round"], row["candidate"]) for row in result} == {(2, "Alexander Stubb")}


def test_statfin_elections_validation_pairs_select_the_same_slice() -> None:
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
        compared = []
        for code in sizes:
            values = selections[code]["values"]
            column = re.search(rf'd\."{code}"(?: AS INTEGER\))? AS (\w+)', direct_sql)
            if column is None:
                # The facade has no sex column; both sides read the total.
                assert code.startswith("sukupuoli") and values == ["SSS"]
                continue
            listed = re.search(rf"\b{column[1]} IN \(([^)]*)\)", odd_sql)
            assert listed is not None
            assert re.findall(r"\w+", listed[1]) == values
            compared.append(column[1])
        assert compared == validation["order_by"]
        assert direct_sql[direct_sql.index("ORDER BY") :] == odd_sql[odd_sql.index("ORDER BY") :]


def test_statfin_elections_warns_about_its_traps() -> None:
    traps = {
        MUNICIPAL: ("NULL is not zero", "142,474", "Never join two tables on party_code", "before 2021"),
        TURNOUT: ("eligible_voters > 0", "invalid ballots", "before 2021"),
        PARLIAMENT: ("Never join two tables on party_code", "Only 2023 also uses 0", "before 2023", "om_fi.ekv2023"),
        EUROPEAN: ("not 'SSS'", "Never join two tables on party_code", "before 2024"),
        PRESIDENT: ("Always filter round", "'11' is invalid ballots", "not zero"),
    }
    for name, table in _tables().items():
        warnings = "\n".join(table["warnings"])
        for trap in (*traps[name], "Filter area_level to one value", "120,000 cells"):
            assert trap in warnings
