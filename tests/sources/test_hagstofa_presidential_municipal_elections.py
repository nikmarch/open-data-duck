from __future__ import annotations

import json
import re
from pathlib import Path

import duckdb

from odd.registry import load_registry


SOURCE_ID = "hagstofa.presidential-municipal-elections"
NAMESPACE = "odd.hagstofa_presidential_municipal_elections.latest"
BASE_URL = "https://px.hagstofa.is/pxen/api/v1/en/Ibuar/kosningar/"
ALL = {"filter": "all", "values": ["*"]}
# table id -> {PxWeb table: dimensions in POST order}
TABLES = {
    "presidential_results": {
        "forsetakosningar/KOS07112.px": ["Candidate and year of election", "Unit", "Constituency"],
        "forsetakosningar/KOS07110.px": ["Candidates and year of election", "Valid votes", "Constituency"],
    },
    "presidential_turnout_by_municipality": {
        "forsetakosningar/KOS07002.px": ["Constituency/Municipality", "Year", "Category", "Sex"],
    },
    "municipal_results_by_party": {
        "sveitastjorn/svf_yfirlit/KOS03103.px": ["Units", "Municipalities", "Year", "Parties"],
    },
    "municipal_results_by_list_2026": {
        "sveitastjorn/svf_urslit/KOS03214b.px": ["Municipality - candidate list", "Unit"],
    },
    "turnout_by_sex_age": {
        "kosningayfirlit/KOS01890.px": ["Sex", "Age", "Elections"],
    },
}
BLOCKED_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
    "getvariable", "current_setting", "duckdb_settings", "duckdb_secrets",
}


def _source() -> dict:
    registry = load_registry(Path("registry/sources.yml"))
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _tables() -> dict[str, dict]:
    return {table["id"]: table for table in _source()["tables"]}


def _discovered() -> dict[str, tuple[str, str]]:
    rows = duckdb.connect().execute(_source()["discovery"]["discover_sql"]).fetchall()
    return {name: (reader, path) for name, reader, path in rows}


def _posts(sql: str) -> list[tuple[str, list[dict]]]:
    calls = re.findall(r"open_data_pxweb_v1_post\(\s*'([^']+)',\s*'([^']+)'", sql)
    return [(url, json.loads(body)["query"]) for url, body in calls]


def _final_columns(sql: str) -> list[str]:
    select_list = sql[sql.rindex("\nSELECT d.") : sql.rindex("\nFROM ")]
    return re.findall(r"(?:\bAS |\bd\.)(\w+)(?=,|$)", select_list)


def _labels(table_id: str, alias: str, label: str | None) -> dict[str, object]:
    """Evaluate the facade expressions that read one label alias."""
    sql = _discovered()[table_id][1]
    select_list = sql[sql.rindex("\nSELECT d.") + len("\nSELECT ") : sql.rindex("\nFROM ")]
    # Keep only the expressions of this alias; the other columns need the data.
    expressions = [
        part for part in re.split(r",\s*(?=d\.|\w+\.label\b|CASE|regexp_|replace|nullif)", select_list)
        if f"{alias}.label" in part and " AS " in part
    ]
    assert expressions
    relation = duckdb.connect().execute(
        f"SELECT {', '.join(expressions)} FROM (SELECT $1::VARCHAR AS label) AS {alias}", [label]
    )
    names = [column[0] for column in relation.description]
    return dict(zip(names, relation.fetchone()))


def test_source_is_a_cc_by_pxweb_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["categories"] == ["elections"]
    assert source["geography"] == [{"level": "country", "code": "IS"}]
    assert source["license_url"] == "https://www.statice.is/publications/open-data-access/"
    assert "CC BY 4.0" in source["attribution"]
    for px_tables in TABLES.values():
        for px_table in px_tables:
            assert px_table.rsplit("/", 1)[1].removesuffix(".px") in source["attribution"]
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["release"]["latest"] == {"method": "static-pxweb-v1-post-query", "url": BASE_URL}
    assert source["discovery"]["namespace"] == NAMESPACE
    assert {table_id: table["ref"] for table_id, table in _tables().items()} == {
        table_id: f"{NAMESPACE}.{table_id}" for table_id in TABLES
    }


def test_facades_read_whole_tables_and_join_live_labels() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]
    assert not set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower())) & BLOCKED_TOKENS
    assert discover_sql.count(";") == 1

    discovered = _discovered()
    assert list(discovered) == list(TABLES)
    for table_id, px_tables in TABLES.items():
        reader, sql = discovered[table_id]
        assert reader == "sql"
        # A dimension left out of the POST could collapse to its total.
        assert _posts(sql) == [
            (BASE_URL + px_table, [{"code": code, "selection": ALL} for code in dimensions])
            for px_table, dimensions in px_tables.items()
        ]
        # Labels (GET) and values (POST) come from the same tables.
        assert sorted(re.findall(r"https://[^']+", sql)) == sorted([BASE_URL + t for t in px_tables] * 2)
        # A code without metadata must surface as a NULL label, not a dropped row.
        assert sql.count("LEFT JOIN") == sql.count("JOIN") == len(next(iter(px_tables.values())))
        assert _final_columns(sql) == list(_tables()[table_id]["columns_hint"])


def test_presidential_labels_are_split_and_harmonised() -> None:
    def candidate(label: str) -> tuple:
        row = _labels("presidential_results", "c", label)
        return row["candidate"], row["year"]

    assert candidate("Halla Tómasdóttir 2024") == ("Halla Tómasdóttir", 2024)
    # 2004-2016 labels have two spaces before the year.
    assert candidate("Guðni Th. Jóhannesson  2016") == ("Guðni Th. Jóhannesson", 2016)
    assert candidate("Total  2004") == ("Total", 2004)
    assert candidate("Alls 2024") == ("Total", 2024)
    for published, measure in (
        ("Number", "Valid votes"),
        ("Number valid votes", "Valid votes"),
        ("Percentage", "Percentage of valid votes"),
    ):
        assert _labels("presidential_results", "m", published) == {"measure": measure}
    assert _labels("presidential_results", "k", "Whole Country") == {"constituency": "Whole country"}


def test_municipality_and_list_are_split() -> None:
    def split(label: str | None) -> tuple:
        row = _labels("municipal_results_by_list_2026", "l", label)
        return row["municipality"], row["list_letter"], row["list_name"]

    assert split("Grímsnes- og Grafningshreppur Ö–listi Betri sveit - fyrir okkur öll") == (
        "Grímsnes- og Grafningshreppur", "Ö", "Betri sveit - fyrir okkur öll",
    )
    assert split("Hörgársveit H–listi H-listi Hörgársveitar") == ("Hörgársveit", "H", "H-listi Hörgársveitar")
    assert split("Rangárþing eystra") == ("Rangárþing eystra", None, "Total")
    assert split(None) == (None, None, None)


def test_area_level_and_election_type_follow_the_labels() -> None:
    levels = {
        "Whole country": "country",
        "Notheast total": "constituency",
        "Reykjavík south": "constituency",
        "Akureyri": "municipality",
        None: None,
    }
    for label, level in levels.items():
        assert _labels("presidential_turnout_by_municipality", "a", label)["area_level"] == level

    elections = {
        "Local government elections 2026": ("municipal", 2026),
        "Presidential electins 2024": ("presidential", 2024),
        "General election 2021": ("parliamentary", 2021),
    }
    for label, expected in elections.items():
        row = _labels("turnout_by_sex_age", "e", label)
        assert (row["election_type"], row["year"]) == expected


def test_validation_pairs_compare_the_same_columns() -> None:
    def projection(sql: str) -> list[str]:
        select_list = sql[sql.index("\nSELECT ") + len("\nSELECT ") : sql.index("\nFROM ")]
        return [part.strip().split(" AS ")[-1] for part in select_list.split(",")]

    for table_id, table in _tables().items():
        assert table["rows_estimate"] > 0
        [validation] = table["validations"]
        direct_sql, odd_sql = validation["direct_sql"], validation["odd_sql"]
        assert validation["id"] == table["ref"]
        assert validation["compare"] == "exact"
        assert f"FROM {table['ref']}\n" in odd_sql
        assert "odd." not in direct_sql
        assert [url for url, _ in _posts(direct_sql)] == [BASE_URL + px_table for px_table in TABLES[table_id]]
        assert projection(direct_sql) == projection(odd_sql)
        assert set(projection(odd_sql)) <= set(table["columns_hint"])
        assert direct_sql[direct_sql.index("\nORDER BY ") :] == odd_sql[odd_sql.index("\nORDER BY ") :]


def test_warnings_cover_the_pitfalls() -> None:
    traps = {
        "presidential_results": ("mixes votes and per cent", "from eight to six", "Exclude both"),
        "presidential_turnout_by_municipality": ("area_level", "Municipalities merge", "Reykjavík has no municipality row"),
        "municipal_results_by_party": ("only for 1974-2018", "2006", "196,094"),
        "municipal_results_by_list_2026": ("Sveitarfélagið Ölfus", "not a party key", "195,235"),
        "turnout_by_sex_age": ("two elections each", "Age groups overlap", "80.8%"),
    }
    for table_id, table in _tables().items():
        warnings = "\n".join(table["warnings"])
        for trap in (*traps[table_id], "list positions"):
            assert trap in warnings
