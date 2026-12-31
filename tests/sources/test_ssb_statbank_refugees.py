from __future__ import annotations

import json
import re
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import duckdb

from odd.registry import load_registry


SOURCE_ID = "ssb.statbank.refugees"
NAMESPACE = "odd.ssb_statbank.latest"
API = "https://data.ssb.no/api/pxwebapi/v2/tables/"
# table id -> (SSB table, SSB dimensions in the order of the key columns)
TABLES = {
    "immigration_reasons": ("07113", ["Innvandringsgrunn", "Lanbakgrunn", "Tid"]),
    "refugees_by_county": ("03810", ["Region", "Kjonn", "Statsborg", "Tid"]),
    "refugees_by_background": ("08382", ["Flyktningstatus", "Statsbrgskap", "Lanbakgrunn", "Tid"]),
    "refugees_by_status": ("14971", ["Flyktningstatus", "Tid"]),
}
# Words the native source SQL policy rejects, also inside string literals.
BLOCKED_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
}  # fmt: skip


def _registry() -> list[dict]:
    return load_registry(Path("registry/sources.yml"))["sources"]


def _source() -> dict:
    return next(source for source in _registry() if source["id"] == SOURCE_ID)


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


def _run_offline(tmp_path: Path, table_id: str, labels: dict[str, dict[str, str]], rows: list[str]) -> list[dict]:
    """Run the real facade SQL on a local metadata file and a local CSV file."""
    sql = _facades()[table_id]
    metadata_url, data_url = _urls(sql)
    metadata, data = tmp_path / f"{table_id}.json", tmp_path / f"{table_id}.csv"
    dimension = {name: {"category": {"label": names}} for name, names in labels.items()}
    metadata.write_text(json.dumps({"dimension": dimension}, ensure_ascii=False), encoding="utf-8")
    data.write_bytes("\r\n".join([",".join(f'"{name}"' for name in [*TABLES[table_id][1], "N"]), *rows, ""]).encode())
    result = duckdb.connect().sql(sql.replace(metadata_url, str(metadata)).replace(data_url, str(data)))
    columns = [column[0] for column in result.description]
    hints = _tables()[table_id]["columns_hint"]
    assert columns == list(hints)
    for name, column_type in zip(columns, result.types, strict=True):
        assert f"({column_type}" in hints[name]
    return [dict(zip(columns, row, strict=True)) for row in result.fetchall()]


def test_ssb_refugees_is_a_cc_by_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["categories"] == ["conflict-humanitarian", "demographics"]
    assert source["geography"] == [{"level": "country", "code": "NO"}]
    assert source["license_url"] == "https://www.ssb.no/en/diverse/lisens"
    assert "CC BY 4.0" in source["attribution"]
    assert all(ssb_table in source["attribution"] for ssb_table, _ in TABLES.values())
    assert source["discovery"]["namespace"] == NAMESPACE
    assert {name: table["ref"] for name, table in _tables().items()} == {name: f"{NAMESPACE}.{name}" for name in TABLES}


def test_ssb_refugees_refs_do_not_clash_with_other_ssb_sources() -> None:
    refs = [
        table["ref"]
        for source in _registry()
        if source.get("discovery", {}).get("namespace") == NAMESPACE
        for table in source["tables"]
    ]
    assert len(refs) == len(set(refs))


def test_ssb_refugees_facades_request_the_whole_table() -> None:
    discover_sql = _source()["discovery"]["discover_sql"].rstrip().removesuffix(";")
    assert ";" not in discover_sql
    assert not set(re.findall(r"[a-z0-9_]+", discover_sql.lower())) & BLOCKED_TOKENS

    for name, sql in _facades().items():
        ssb_table, dimensions = TABLES[name]
        metadata_url, data_url = _urls(sql)
        # Codes differ between tables, so the labels must come from the table being read.
        assert metadata_url == f"{API}{ssb_table}/metadata?lang=en"
        assert data_url.startswith(f"{API}{ssb_table}/data?")
        # A literal * makes DuckDB treat the URL as a glob.
        assert not set(data_url) & set("*[]")
        assert _selection(data_url) == dict.fromkeys([*dimensions, "ContentsCode"], "*")
        # The CSV columns are renamed by position, so stub fixes their order.
        assert parse_qs(urlsplit(data_url).query)["stub"] == [",".join(dimensions)]


def test_ssb_refugees_labels_each_dimension_from_its_own_codes(tmp_path: Path) -> None:
    [reason] = _run_offline(
        tmp_path,
        "immigration_reasons",
        {"Innvandringsgrunn": {"03": "Refugee"}, "Lanbakgrunn": {"1": "Europe"}},
        ['"03","1","2022",31199'],
    )
    assert reason == {
        "reason_code": "03", "reason": "Refugee", "region_code": "1", "region": "Europe", "year": 2022, "persons": 31199,
    }  # fmt: skip

    [old, new] = _run_offline(
        tmp_path,
        "refugees_by_county",
        {
            "Region": {"02": "Akershus (-2019)", "32": "Akershus"},
            "Kjonn": {"1": "Males"},
            "Statsborg": {"000": "Norwegian citizenship"},
        },
        ['"02","1","000","2026",0', '"32","1","000","2026",7'],
    )
    # Leading zeros stay, and a county outside its period keeps the published 0.
    assert (old["county_code"], old["county"], old["refugees"]) == ("02", "Akershus (-2019)", 0)
    assert (new["county"], new["sex"], new["citizenship"], new["refugees"]) == ("Akershus", "Males", "Norwegian citizenship", 7)

    # The code '01' is used by two dimensions with different labels.
    [background] = _run_offline(
        tmp_path,
        "refugees_by_background",
        {"Flyktningstatus": {"01": "Principal applicants"}, "Statsbrgskap": {"01": "Norwegian"}, "Lanbakgrunn": {"006": "Africa"}},
        ['"01","01","006","2010",5'],
    )
    assert (background["status"], background["citizenship"], background["background"]) == ("Principal applicants", "Norwegian", "Africa")


def test_ssb_refugees_groups_statuses_and_keeps_unknown_codes(tmp_path: Path) -> None:
    groups = {
        "712": "principal", "711": "principal", "713": "principal", "71": "principal",
        "999": "family", "74u": "family", "99b": "family", "new": None,
    }  # fmt: skip
    labels = {"Flyktningstatus": {code: f"{code} name" for code in groups if code != "new"}}
    rows = _run_offline(tmp_path, "refugees_by_status", labels, [f'"{code}","2026",..' for code in groups])

    assert {row["status_code"]: row["status_group"] for row in rows} == groups
    assert {row["status_code"]: row["status"] for row in rows}["new"] is None
    assert {row["refugees"] for row in rows} == {None}


def test_ssb_refugees_validation_pairs_select_the_same_slice() -> None:
    for name, table in _tables().items():
        ssb_table, dimensions = TABLES[name]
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
            assert f"{dimension} AS {column}" in direct_sql
            values = selection[dimension].split(",")
            rows *= len(values)
            quoted = values if dimension == "Tid" else [f"'{value}'" for value in values]
            assert f"{column} IN ({', '.join(quoted)})" in odd_sql
        assert validation["limit"] == rows
        assert direct_sql[direct_sql.index("ORDER BY") :] == odd_sql[odd_sql.index("ORDER BY") :]


def test_ssb_refugees_warns_about_its_traps() -> None:
    same_people = "The three refugee tables describe the same people"
    traps = {
        "immigration_reasons": ("Do not add or compare them directly", "Leave it out when you sum", "without Nordic citizenship"),
        "refugees_by_county": (same_people, "no figures for 2011 and 2012", "is 0, not NULL", "not rates"),
        "refugees_by_background": (same_people, "no total rows", "Children born in Norway are not included"),
        "refugees_by_status": (same_people, "not people who wait for a decision", "not only people from Ukraine"),
    }
    for name, table in _tables().items():
        assert table["rows_estimate"] > 0
        warnings = "\n".join(table["warnings"])
        for trap in traps[name]:
            assert trap in warnings
