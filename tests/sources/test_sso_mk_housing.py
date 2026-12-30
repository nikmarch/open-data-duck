from __future__ import annotations

import json
import re
from pathlib import Path

import duckdb
import pytest

from odd.registry import load_registry


SOURCE_ID = "sso_mk.housing"
NAMESPACE = "odd.sso_mk_housing.latest"
BASE_URL = "https://makstat.stat.gov.mk/PXWeb/api/v1/en/MakStat/Gradeznistvo"
MONTHLY_URL = f"{BASE_URL}/MesecPodatociGradeznistvo/MesecGradeznistvo2021"
# table id -> (PxWeb table URL, PxWeb variable codes in cube order)
TABLES = {
    "completed_dwellings": (
        f"{BASE_URL}/PodatociZaStanovi/225_GradOpstZavrsStan_ml.px",
        ["Година", "НТЕС ниво 4 Општини", "Број/површина на завршени станови според видот"],
    ),
    "building_permits_monthly": (
        f"{MONTHLY_URL}/500_Grad_RegOpst_OdobrenijaBrojInvVrMesecno_ml.px",
        [
            "Месец",
            "Број на издадени одобренија за градење по видови инвеститор по региони и општини",
            "Општини/Регион",
        ],
    ),
    "planned_dwellings_monthly": (
        f"{MONTHLY_URL}/525_Grad_RegOpst_OdobrenijaStanoviMesecno_ml.px",
        [
            "Месец",
            "Предвиден број на станови, вкупно и според бројот на собите по региони и општини, по месеци",
            "Општини/Регион",
        ],
    ),
    "illegal_structures": (
        f"{BASE_URL}/BezravnoIzgradeniObjekti/200_Grad_Opst_BespravniVid_ml.px",
        ["НТЕС ниво 4 Општини", "Година", "Вкупно објекти/Видови објекти"],
    ),
}
POSTS = {table_id: 3 if table_id == "planned_dwellings_monthly" else 1 for table_id in TABLES}
ALL = {"filter": "all", "values": ["*"]}
CYRILLIC_M = "\u041c"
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
    assert [reader for _, reader, _ in rows] == ["sql"] * len(TABLES)
    return {name: sql for name, _, sql in rows}


def _selections(sql: str) -> list[dict[str, dict]]:
    """One {variable code: selection} mapping per POST in the SQL."""
    bodies = re.findall(r"'(\{\"query\":.*?\})'\s*\)", sql, re.S)
    assert bodies, sql
    return [{item["code"]: item["selection"] for item in json.loads(body)["query"]} for body in bodies]


def _run_offline(table_id: str, rows: list[tuple], labels: list[dict]) -> list[dict]:
    """Run the real facade SQL with each POST and the metadata GET replaced by local tables."""
    sql = _facades()[table_id]
    con = duckdb.connect()
    con.execute("CREATE TABLE cube_rows (a VARCHAR, b VARCHAR, c VARCHAR, v DOUBLE)")
    con.executemany("INSERT INTO cube_rows VALUES (?, ?, ?, ?)", rows)
    con.execute("CREATE TABLE metadata AS SELECT ? AS content", [json.dumps({"title": "t", "variables": labels})])
    measures = [selection[TABLES[table_id][1][1]] for selection in _selections(sql)]

    def local_post(_: re.Match) -> str:
        selection = measures.pop(0)
        if selection == ALL:
            return "cube_rows"
        codes = ", ".join(f"'{code}'" for code in selection["values"])
        return f"(SELECT * FROM cube_rows WHERE b IN ({codes}))"

    sql, posts = re.subn(r"open_data_pxweb_v1_post\(.*?\}'\s*\)", local_post, sql, flags=re.S)
    sql, gets = re.subn(r"read_text\('[^']+'\)", "metadata", sql)
    assert (posts, gets) == (POSTS[table_id], 1)
    result = con.execute(f"SELECT * FROM ({sql}) ORDER BY ALL")
    columns = [column[0] for column in result.description]
    assert columns == list(_tables()[table_id]["columns_hint"])
    return [dict(zip(columns, row)) for row in result.fetchall()]


def test_sso_mk_housing_is_an_attribution_only_pxweb_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["categories"] == ["property-housing"]
    assert source["geography"] == [{"level": "country", "code": "MK"}]
    assert source["license_url"] == "https://www.stat.mk/en/about-us/policies-and-strategies/open-data"
    assert "Source: State Statistical Office" in source["attribution"]
    assert source["discovery"]["namespace"] == NAMESPACE
    assert {table["id"]: table["ref"] for table in source["tables"]} == {
        table_id: f"{NAMESPACE}.{table_id}" for table_id in TABLES
    }


def test_sso_mk_housing_facades_request_the_whole_cube() -> None:
    discover_sql = _source()["discovery"]["discover_sql"].rstrip().removesuffix(";")
    assert ";" not in discover_sql
    assert not set(re.findall(r"[a-z0-9_]+", discover_sql.lower())) & BLOCKED_TOKENS

    facades = _facades()
    assert list(facades) == list(TABLES)
    for table_id, sql in facades.items():
        url, variables = TABLES[table_id]
        # Labels (GET) and data (POST) come from the same table.
        assert sql.count(f"'{url}'") == POSTS[table_id] + 1
        requests = _selections(sql)
        assert len(requests) == POSTS[table_id]
        assert all(list(request) == variables for request in requests)
        for joined in re.findall(r"\.variable = '([^']+)'", sql):
            assert joined in variables
        if table_id != "planned_dwellings_monthly":
            assert all(selection == ALL for selection in requests[0].values())


def test_sso_mk_housing_splits_planned_dwellings_below_the_cell_cap() -> None:
    month, measure, area = TABLES["planned_dwellings_monthly"][1]
    requests = _selections(_facades()["planned_dwellings_monthly"])

    assert all(request[month] == ALL and request[area] == ALL for request in requests)
    parts = [request[measure]["values"] for request in requests]
    assert sorted(code for part in parts for code in part) == [str(code) for code in range(10)]
    # 89 areas; room for 270 months (mid-2032) under the 100,000-cell limit.
    assert max(map(len, parts)) * 89 * 270 < 100_000


def test_sso_mk_housing_reads_labels_in_one_request() -> None:
    """MakStat answers HTTP 429 after 10 calls in 10 s; read_json would send four requests for the labels."""
    assert _source()["discovery"]["force_download"] is True
    for sql in _facades().values():
        assert sql.count("read_text(") == 1
        assert "read_json" not in sql


@pytest.mark.parametrize("table_id", ["building_permits_monthly", "planned_dwellings_monthly"])
def test_sso_mk_housing_monthly_facades_clean_months_and_areas(table_id: str) -> None:
    _, measure, area = TABLES[table_id][1]
    rows = _run_offline(
        table_id,
        [
            (f"2024{CYRILLIC_M}09", "0", "0", 3.0),
            ("2024M10", "0", "1", 2.0),
            ("2024M10", "3", "2", None),
        ],
        [
            {"code": measure, "values": ["0", "3"], "valueTexts": ["Number", " 2 rooms"]},
            {"code": area, "values": ["0", "1", "2"], "valueTexts": ["Total", "Vardar Region", "     Veles"]},
        ],
    )

    assert [tuple(row.values()) for row in rows] == [
        ("2024M09", "0", "Number", "0", "Total", "country", 3.0),
        ("2024M10", "0", "Number", "1", "Vardar Region", "region", 2.0),
        ("2024M10", "3", "2 rooms", "2", "Veles", "municipality", None),
    ]


def test_sso_mk_housing_planned_dwellings_returns_each_measure_once() -> None:
    _, measure, area = TABLES["planned_dwellings_monthly"][1]
    codes = [str(code) for code in range(10)]
    rows = _run_offline(
        "planned_dwellings_monthly",
        [("2024M10", code, "0", float(code)) for code in codes],
        [
            {"code": measure, "values": codes, "valueTexts": [f"measure {code}" for code in codes]},
            {"code": area, "values": ["0"], "valueTexts": ["Total"]},
        ],
    )

    assert [(row["measure_code"], row["measure"], row["value"]) for row in rows] == [
        (code, f"measure {code}", float(code)) for code in codes
    ]


def test_sso_mk_housing_yearly_facades_label_and_mark_the_country() -> None:
    _, area, measure = TABLES["completed_dwellings"][1]
    completed = _run_offline(
        "completed_dwellings",
        [("2025", "0", "2", 5.0), ("2025", "1", "2", None)],
        [
            {"code": area, "values": ["0", "1"], "valueTexts": ["Republic of Macedonia", "Aerodrom"]},
            {"code": measure, "values": ["2"], "valueTexts": ["1-room"]},
        ],
    )
    assert [tuple(row.values()) for row in completed] == [
        ("2025", "0", "Republic of Macedonia", "country", "2", "1-room", 5.0),
        ("2025", "1", "Aerodrom", "municipality", "2", "1-room", None),
    ]

    area, _, structure = TABLES["illegal_structures"][1]
    illegal = _run_offline(
        "illegal_structures",
        [("0", "2025", "4", 7.0), ("2", "2025", "4", None)],
        [
            {"code": area, "values": ["0", "2"], "valueTexts": ["Republic of North Macedonia", "Butel"]},
            {"code": structure, "values": ["4"], "valueTexts": ["Garages"]},
        ],
    )
    assert [tuple(row.values()) for row in illegal] == [
        ("0", "Republic of North Macedonia", "country", "2025", "4", "Garages", 7.0),
        ("2", "Butel", "municipality", "2025", "4", "Garages", None),
    ]


def test_sso_mk_housing_validation_pairs_select_the_same_slice() -> None:
    for table_id, table in _tables().items():
        url, variables = TABLES[table_id]
        [validation] = table["validations"]
        direct_sql, odd_sql = validation["direct_sql"], validation["odd_sql"]

        assert validation["id"] == table["ref"]
        assert validation["compare"] == "exact"
        assert f"FROM {table['ref']}\n" in odd_sql
        assert f"'{url}'" in direct_sql
        [selections] = _selections(direct_sql)
        assert list(selections) == variables
        for selection in selections.values():
            assert selection["filter"] == "item"
            for code in selection["values"]:
                assert f"'{code}'" in odd_sql
        assert direct_sql[direct_sql.index("ORDER BY") :] == odd_sql[odd_sql.index("ORDER BY") :]


def test_sso_mk_housing_warns_about_units_levels_and_gaps() -> None:
    traps = {
        "completed_dwellings": ("dwellings and m2 are in the same column", "no figures after 2012"),
        "building_permits_monthly": ("thousand denars are in the same column", "Cyrillic", "area_level"),
        "planned_dwellings_monthly": ("not finished homes", "Cyrillic", "three POSTs", "area_level"),
        "illegal_structures": ("2025 is incomplete", "NULL has two meanings"),
    }
    for table_id, table in _tables().items():
        warnings = "\n".join(table["warnings"])
        assert table["rows_estimate"] > 0
        for trap in (*traps[table_id], "differ between tables", "HTTP 429"):
            assert trap in warnings
