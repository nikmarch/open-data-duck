from __future__ import annotations

import json
import re
from pathlib import Path

import duckdb
import pytest

from odd.registry import load_registry


SOURCE_ID = "sso_mk.justice"
NAMESPACE = "odd.sso_mk_justice.latest"
BASE_URL = "https://makstat.stat.gov.mk/PXWeb/api/v1/en/MakStat/Sudstvo"
# table id -> (PxWeb table URL, PxWeb variable codes in cube order)
TABLES = {
    "adults_by_offence_group_stage": (
        f"{BASE_URL}/ObvinetiOsudeniStoriteli/100_SK_Mk_T1_ml.px",
        ["Кривични дела", "Година", "Пријавени,обвинети и осудени"],
    ),
    "convicted_adults_by_offence_sentence": (
        f"{BASE_URL}/ObvinetiOsudeniStoriteli/275_SK2_Mk_T13_ml.px",
        ["кривични дела", "Година", "Санкции"],
    ),
    "reported_adults_by_prosecutor_office": (
        f"{BASE_URL}/PrijaveniPolnoletniStoriteli/100_SK1_Mk_T1b_ml.px",
        ["Основни јавни обвинителства", "Година", "Групи на кривичните дела"],
    ),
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
    assert [reader for _, reader, _ in rows] == ["sql"] * len(TABLES)
    return {name: sql for name, _, sql in rows}


def _selections(sql: str) -> dict[str, dict]:
    match = re.search(r"'(\{\"query\":.*?\})'\s*\)", sql, re.S)
    assert match is not None, sql
    return {item["code"]: item["selection"] for item in json.loads(match.group(1))["query"]}


def _run_offline(table_id: str, rows: list[tuple], labels: list[dict]) -> list[tuple]:
    """Run the real facade SQL with the POST and the metadata GET replaced by local tables."""
    sql = _facades()[table_id]
    con = duckdb.connect()
    con.execute("CREATE TABLE cube (a VARCHAR, b VARCHAR, c VARCHAR, persons DOUBLE)")
    con.executemany("INSERT INTO cube VALUES (?, ?, ?, ?)", rows)
    con.execute("CREATE TABLE metadata AS SELECT ? AS content", [json.dumps({"title": "t", "variables": labels})])
    sql, posts = re.subn(r"open_data_pxweb_v1_post\(.*?\}'\s*\)", "cube", sql, flags=re.S)
    sql, gets = re.subn(r"read_text\('[^']+'\)", "metadata", sql)
    assert (posts, gets) == (1, 1)
    result = con.execute(f"SELECT * FROM ({sql}) ORDER BY ALL")
    assert [column[0] for column in result.description] == list(_tables()[table_id]["columns_hint"])
    return result.fetchall()


def test_sso_mk_justice_is_an_attribution_only_pxweb_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["categories"] == ["crime-justice"]
    assert source["geography"] == [{"level": "country", "code": "MK"}]
    assert source["license_url"] == "https://www.stat.mk/en/about-us/policies-and-strategies/open-data"
    assert "Source: State Statistical Office" in source["attribution"]
    assert source["discovery"]["namespace"] == NAMESPACE
    assert {table["id"]: table["ref"] for table in source["tables"]} == {
        table_id: f"{NAMESPACE}.{table_id}" for table_id in TABLES
    }


def test_sso_mk_justice_facades_request_the_whole_cube() -> None:
    discover_sql = _source()["discovery"]["discover_sql"].rstrip().removesuffix(";")
    assert ";" not in discover_sql
    assert not set(re.findall(r"[a-z0-9_]+", discover_sql.lower())) & BLOCKED_TOKENS

    facades = _facades()
    assert list(facades) == list(TABLES)
    for table_id, sql in facades.items():
        url, variables = TABLES[table_id]
        # Labels (GET) and data (POST) come from the same table.
        assert sql.count(f"'{url}'") == 2
        selections = _selections(sql)
        assert list(selections) == variables
        assert all(selection == {"filter": "all", "values": ["*"]} for selection in selections.values())
        for joined in re.findall(r"\.variable = '([^']+)'", sql):
            assert joined in variables


def test_sso_mk_justice_reads_labels_in_one_request() -> None:
    """MakStat answers HTTP 429 after 10 calls in 10 s; read_json would send four requests for the labels."""
    assert _source()["discovery"]["force_download"] is True
    for sql in _facades().values():
        assert sql.count("read_text(") == 1
        assert "read_json" not in sql


def test_sso_mk_justice_sentence_facade_cleans_labels_and_marks_levels() -> None:
    offence, _, measure = TABLES["convicted_adults_by_offence_sentence"][1]
    names = {
        "1": "Total",
        "110": "Crimes against the public order",
        "115": "Criminal association",
        "131": ".... Terrorist organisation",
        "136": "….Sexual harassment",
        "3": "....Murder",
    }
    rows = _run_offline(
        "convicted_adults_by_offence_sentence",
        [(code, "2025", "1", 1.0) for code in names],
        [
            {"code": offence, "values": list(names), "valueTexts": list(names.values())},
            {"code": measure, "values": ["1"], "valueTexts": ["Total convicted persons"]},
        ],
    )

    assert {row[0]: (row[1], row[2]) for row in rows} == {
        "1": ("Total", "total"),
        "110": ("Crimes against the public order", "group"),
        "115": ("Criminal association", "offence"),
        "131": ("Terrorist organisation", "offence"),
        "136": ("Sexual harassment", "offence"),
        "3": ("Murder", "offence"),
    }
    assert {row[3:] for row in rows} == {("2025", "1", "Total convicted persons", 1.0)}


@pytest.mark.parametrize("table_id", ["adults_by_offence_group_stage", "reported_adults_by_prosecutor_office"])
def test_sso_mk_justice_facades_label_each_dimension_from_its_own_variable(table_id: str) -> None:
    first, _, last = TABLES[table_id][1]
    rows = _run_offline(
        table_id,
        [("1", "2025", "1", 5.0), ("2", "2025", "1", None)],
        [
            {"code": first, "values": ["1", "2"], "valueTexts": ["first 1", "first 2"]},
            {"code": last, "values": ["1"], "valueTexts": ["last 1"]},
        ],
    )

    assert rows == [("1", "first 1", "2025", "1", "last 1", 5.0), ("2", "first 2", "2025", "1", "last 1", None)]


def test_sso_mk_justice_validation_pairs_select_the_same_slice() -> None:
    for table_id, table in _tables().items():
        url, variables = TABLES[table_id]
        [validation] = table["validations"]
        direct_sql, odd_sql = validation["direct_sql"], validation["odd_sql"]

        assert validation["id"] == table["ref"]
        assert validation["compare"] == "exact"
        assert f"FROM {table['ref']}\n" in odd_sql
        assert f"'{url}'" in direct_sql
        selections = _selections(direct_sql)
        assert list(selections) == variables
        for selection in selections.values():
            if selection["filter"] == "item":
                for code in selection["values"]:
                    assert f"'{code}'" in odd_sql
        assert direct_sql[direct_sql.index("ORDER BY") :] == odd_sql[odd_sql.index("ORDER BY") :]


def test_sso_mk_justice_warns_about_totals_codes_and_rates() -> None:
    traps = {
        "adults_by_offence_group_stage": ("not a conviction rate", "never sum over stage_code"),
        "convicted_adults_by_offence_sentence": ("Filter offence_level", "Measures overlap"),
        "reported_adults_by_prosecutor_office": ("Known perpetrators only", "are both totals"),
    }
    for table_id, table in _tables().items():
        warnings = "\n".join(table["warnings"])
        assert table["rows_estimate"] > 0
        for trap in (*traps[table_id], "Offence codes differ", "NULL is the source's '-'", "HTTP 429"):
            assert trap in warnings
