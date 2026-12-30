from __future__ import annotations

import json
import re
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import duckdb

from odd.registry import load_registry


SOURCE_ID = "ssb.statbank.sanctions"
NAMESPACE = "odd.ssb_statbank.latest"
API = "https://data.ssb.no/api/pxwebapi/v2/tables/"
# table id -> (SSB table, SSB dimensions in the order of the key columns)
TABLES = {
    "penal_sanctions": ("10622", ["ReaksjonsType", "HovedlovbruddKrim", "Tid"]),
    "prison_population": ("10530", ["FengslingType", "Alder", "Kjonn", "Tid"]),
    "prison_population_citizenship": ("10533", ["FengslingType", "HovedlovbruddKrim", "Statsbrgskap1", "Tid"]),
    "reoffending": ("09424", ["AntAarTilbakefall", "Kjonn", "Alder", "Tid"]),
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


def test_ssb_sanctions_is_a_cc_by_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["categories"] == ["crime-justice"]
    assert source["geography"] == [{"level": "country", "code": "NO"}]
    assert source["license_url"] == "https://www.ssb.no/en/diverse/lisens"
    assert "CC BY 4.0" in source["attribution"]
    assert all(ssb_table in source["attribution"] for ssb_table, _ in TABLES.values())
    assert source["discovery"]["namespace"] == NAMESPACE
    assert {name: table["ref"] for name, table in _tables().items()} == {name: f"{NAMESPACE}.{name}" for name in TABLES}


def test_ssb_sanctions_refs_do_not_clash_with_other_ssb_sources() -> None:
    refs = [
        table["ref"]
        for source in load_registry(Path("registry/sources.yml"))["sources"]
        if source.get("discovery", {}).get("namespace") == NAMESPACE
        for table in source["tables"]
    ]
    assert len(refs) == len(set(refs))


def test_ssb_sanctions_facades_request_the_whole_table() -> None:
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


def test_ssb_sanctions_classifies_offence_lists_and_sanction_levels(tmp_path: Path) -> None:
    offences = {
        "1AAAAA-9ZZZZz": ("All groups of offences", "current group", 0),
        "4AAAAA-4ZZZZz": ("¬ Violence and maltreatment", "current group", 1),
        "4AAAAA-4ZZZZZ": ("¬ Violence and maltreatment", "current type", 1),
        "4ACZZZ": ("¬¬¬ Murder", "current type", 3),
        "01": ("All groups of offences", "legacy group", 0),
        # SSB publishes the old groups without the indent mark.
        "12": ("Offences of violence", "legacy group", 1),
        "AAAAA-ZZZZZ": ("All types of offences", "legacy type", 0),
        "BAAAA-BZZZZ": ("¬ Misdemeanours", "legacy type", 1),
        "AAMDZ": ("¬¬¬¬ Ill¬treatment within family relations", "legacy type", 4),
    }
    levels = {"AA-YZ": "total", "RA-RZ": "type", "RA": "part"}
    labels = {
        "ReaksjonsType": {"AA-YZ": "All types", "RA-RZ": "Prison", "RA": "¬ Prison only"},
        "HovedlovbruddKrim": {code: label for code, (label, _, _) in offences.items()},
    }
    rows = [f'"AA-YZ","{code}","2010",5' for code in offences] + [f'"{code}","99","1997",.' for code in levels]
    result = _run_offline(tmp_path, "penal_sanctions", labels, rows)

    known = {row["offence_code"]: (row["offence_list"], row["offence_depth"]) for row in result if row["sanctions"] == 5}
    assert known == {code: (offence_list, depth) for code, (_, offence_list, depth) in offences.items()}
    names = {row["offence_code"]: row["offence"] for row in result}
    assert names["4ACZZZ"] == "Murder"
    assert names["AAMDZ"] == "Ill-treatment within family relations"
    # '.' is NULL, and a code that is missing in the metadata stays visible without a label.
    missing = [row for row in result if row["offence_code"] == "99"]
    assert {row["sanction_code"]: row["sanction_level"] for row in missing} == levels
    assert {(row["offence"], row["year"], row["sanctions"]) for row in missing} == {(None, 1997, None)}


def test_ssb_sanctions_classifies_prison_and_citizenship_levels(tmp_path: Path) -> None:
    citizenships = {
        "000-998": "total", "000-999": "duplicate", "990": "duplicate", "000-980": "subtotal", "000-899": "subtotal",
        "000-199": "continent", "801-899": "continent", "980-981": "other", "990-991": "other", "000": "country", "131": "country",
    }  # fmt: skip
    offences = {
        "1AAAAA-ZZZZZz": ("current", "total"), "1AAAAA-9ZZZZz": ("current", "subtotal"), "ZZZZZZ-ZZZZZz": ("current", "group"),
        "00": ("legacy", "total"), "01": ("legacy", "subtotal"), "99": ("legacy", "group"),
    }  # fmt: skip
    prisons = {"0-8": "total", "1": "type", "2-3": "type", "2": "part", "3": "part", "4": "type", "6": "type"}
    labels = {
        "FengslingType": {code: f"¬ {code} name" for code in prisons},
        "HovedlovbruddKrim": {code: code for code in offences},
        "Statsbrgskap1": {code: code for code in citizenships},
    }
    rows = [f'"0-8","00","{code}","2012",1' for code in citizenships]
    rows += [f'"0-8","{code}","000","2012",2' for code in offences]
    rows += [f'"{code}","00","000","2012",..' for code in prisons]
    result = _run_offline(tmp_path, "prison_population_citizenship", labels, rows)

    assert {row["citizenship_code"]: row["citizenship_level"] for row in result if row["prisoners"] == 1} == citizenships
    assert {row["offence_code"]: (row["offence_list"], row["offence_level"]) for row in result if row["prisoners"] == 2} == offences
    unknown = [row for row in result if row["prisoners"] is None]
    assert {row["imprisonment_code"]: row["imprisonment_level"] for row in unknown} == prisons
    assert unknown[0]["imprisonment"] == "0-8 name"


def test_ssb_sanctions_reoffending_and_prison_population_label_each_dimension(tmp_path: Path) -> None:
    [total, two] = _run_offline(
        tmp_path,
        "reoffending",
        {
            "AntAarTilbakefall": {"01-05": "All years with recidivism", "02": "2 years with recidivism"},
            "Kjonn": {"1": "Males"},
            "Alder": {"5-14": "5-14 years (1)"},
        },
        ['"01-05","1","5-14","2020",30', '"02","1","5-14","2020",7'],
    )
    assert (total["years_with_new_charge"], total["persons_charged"]) == (None, 30)
    assert (two["recharge_code"], two["years_with_new_charge"], two["base_year"]) == ("02", 2, 2020)
    assert (two["sex"], two["age"]) == ("Males", "5-14 years (1)")

    [prison] = _run_offline(
        tmp_path,
        "prison_population",
        {"FengslingType": {"1": "Custody"}, "Alder": {"15-17": "15-17 years"}, "Kjonn": {"1": "Males"}},
        ['"1","15-17","1","2025",3'],
    )
    # The same code '1' gets the label of its own dimension.
    assert (prison["imprisonment"], prison["age"], prison["sex"], prison["prisoners"]) == ("Custody", "15-17 years", "Males", 3)


def test_ssb_sanctions_validation_pairs_select_the_same_slice() -> None:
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


def test_ssb_sanctions_warns_about_its_traps() -> None:
    prison = ("on 1 January", "Filter imprisonment_level to one value", "electronic monitoring at home from 2009")
    traps = {
        "penal_sanctions": ("Fix one offence_list", "start in 2002", "on-the-spot fines", "not people", "are 0, not NULL"),
        "prison_population": (*prison, "Unknown age is not random"),
        "prison_population_citizenship": (*prison, "fewer than 20, not zero", "includes Norway and Turkey", "not rates"),
        "reoffending": ("counts years, not charges", "not a conviction", "ages 5-14 cannot be compared", "divided by"),
    }
    for name, table in _tables().items():
        assert table["rows_estimate"] > 0
        warnings = "\n".join(table["warnings"])
        for trap in (*traps[name], "40 requests per minute"):
            assert trap in warnings
