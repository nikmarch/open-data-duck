from __future__ import annotations

import json
import re
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import duckdb

from odd.registry import load_registry


SOURCE_ID = "ssb.statbank.voter-survey"
NAMESPACE = "odd.ssb_statbank.latest"
API = "https://data.ssb.no/api/pxwebapi/v2/tables/"
# table id -> (SSB table, SSB dimensions in the order of the key columns)
TABLES = {
    "voters_by_sex": ("09624", ["PolitParti", "Kjonn", "Tid"]),
    "voters_by_age": ("13554", ["PolitParti", "Kjonn", "Alder", "Tid"]),
    "voters_by_education": ("13555", ["PolitParti", "UtdanNivaa", "Kjonn", "Tid"]),
    "voters_by_income": ("13698", ["PolitParti", "Kjonn", "Alder", "BruttoInnte", "Tid"]),
    "voters_by_labour_status": ("13589", ["PolitParti", "ArbStyrkStatus", "Kjonn", "Tid"]),
    "voters_by_background": ("11729", ["PolitParti", "InnvandrLandbakgr", "Kjonn", "Tid"]),
    "important_issues": ("11660", ["ViktigsteSak", "Tid"]),
    "voters_came_from": ("11659", ["PolitPartiForrige", "PolitPartiDette", "Tid"]),
    "voters_went_to": ("11666", ["PolitPartiNeste", "PolitPartiDette", "Tid"]),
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
    data.write_bytes("\r\n".join([",".join(f'"{name}"' for name in [*TABLES[table_id][1], "Velgere"]), *rows, ""]).encode())
    result = duckdb.connect().sql(sql.replace(metadata_url, str(metadata)).replace(data_url, str(data)))
    columns = [column[0] for column in result.description]
    hints = _tables()[table_id]["columns_hint"]
    assert columns == list(hints)
    for name, column_type in zip(columns, result.types, strict=True):
        assert f"({column_type}" in hints[name]
    return [dict(zip(columns, row, strict=True)) for row in result.fetchall()]


def test_ssb_voter_survey_is_a_cc_by_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["categories"] == ["elections", "demographics"]
    assert source["geography"] == [{"level": "country", "code": "NO"}]
    assert source["license_url"] == "https://www.ssb.no/en/diverse/lisens"
    assert "CC BY 4.0" in source["attribution"]
    assert all(ssb_table in source["attribution"] for ssb_table, _ in TABLES.values())
    assert source["discovery"]["namespace"] == NAMESPACE
    assert {name: table["ref"] for name, table in _tables().items()} == {name: f"{NAMESPACE}.{name}" for name in TABLES}


def test_ssb_voter_survey_refs_do_not_clash_with_other_ssb_sources() -> None:
    refs = [
        table["ref"]
        for source in _registry()
        if source.get("discovery", {}).get("namespace") == NAMESPACE
        for table in source["tables"]
    ]
    assert len(refs) == len(set(refs))


def test_ssb_voter_survey_facades_request_the_whole_table() -> None:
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
        # Every table ends in the election year and the percent.
        assert "d.year,\n       d.percent\n" in sql


def test_ssb_voter_survey_labels_each_dimension_from_its_own_codes(tmp_path: Path) -> None:
    [old, new] = _run_offline(
        tmp_path,
        "voters_by_sex",
        {"PolitParti": {"02": "Progress Party"}, "Kjonn": {"0": "Both sexes"}},
        ['"02","0","1969",..', '"02","0","2025",24'],
    )
    # Leading zeros stay, and '..' is NULL rather than 0.
    assert old == {"party_code": "02", "party": "Progress Party", "sex_code": "0", "sex": "Both sexes", "year": 1969, "percent": None}
    assert (new["year"], new["percent"]) == (2025, 24)

    # Age codes with a dash and a plus sign stay as text, and the typo in the label is kept as published.
    [young, old] = _run_offline(
        tmp_path,
        "voters_by_age",
        {"PolitParti": {"02": "Progress Party"}, "Kjonn": {"1": "Males"}, "Alder": {"18-34": "18-34 years", "70+": "70 years or older"}},
        ['"02","1","18-34","2025",38', '"02","1","70+","2025",20'],
    )
    assert (young["age_group_code"], young["age_group"], young["sex"], young["percent"]) == ("18-34", "18-34 years", "Males", 38)
    assert (old["age_group_code"], old["age_group"]) == ("70+", "70 years or older")

    # Income has two total codes that are not plain digits.
    [income] = _run_offline(
        tmp_path,
        "voters_by_income",
        {"PolitParti": {"03": "Conservative Party"}, "Kjonn": {"0": "Both sexes"}, "Alder": {"999A": "All ages"}, "BruttoInnte": {"05": "NOK 900 000 or more"}},
        ['"03","0","999A","05","2025",27'],
    )
    assert (income["age_group_code"], income["age_group"], income["income_code"], income["income"], income["percent"]) == (
        "999A", "All ages", "05", "NOK 900 000 or more", 27,
    )  # fmt: skip

    # Labour force status codes contain dots.
    [status] = _run_offline(
        tmp_path,
        "voters_by_labour_status",
        {"PolitParti": {"02": "Progress Party"}, "ArbStyrkStatus": {"U.04-U.05": "Recipients of disability benefits"}, "Kjonn": {"0": "Both sexes"}},
        ['"02","U.04-U.05","0","2025",31'],
    )
    assert (status["status_code"], status["status"], status["percent"]) == ("U.04-U.05", "Recipients of disability benefits", 31)

    # An unknown code keeps its row with a NULL label.
    [issue] = _run_offline(tmp_path, "important_issues", {"ViktigsteSak": {"05": "Taxation"}}, ['"new","2025",1'])
    assert (issue["issue_code"], issue["issue"], issue["percent"]) == ("new", None, 1)


def test_ssb_voter_survey_keeps_switching_direction_apart(tmp_path: Path) -> None:
    # Codes F.. are the previous party and T.. the current party in both tables, whatever SSB's dimension order.
    [came] = _run_offline(
        tmp_path,
        "voters_came_from",
        {"PolitPartiForrige": {"IS": "Not voted"}, "PolitPartiDette": {"T01": "To the Labor Party"}},
        ['"IS","T01","2025",14'],
    )
    assert came == {
        "from_party_code": "IS", "from_party": "Not voted", "to_party_code": "T01", "to_party": "To the Labor Party", "year": 2025, "percent": 14,
    }  # fmt: skip

    [went] = _run_offline(
        tmp_path,
        "voters_went_to",
        {"PolitPartiNeste": {"T01": "To the Labor Party"}, "PolitPartiDette": {"F05": "From the Centre Party"}},
        ['"T01","F05","2025",24'],
    )
    assert went == {
        "to_party_code": "T01", "to_party": "To the Labor Party", "from_party_code": "F05", "from_party": "From the Centre Party", "year": 2025, "percent": 24,
    }  # fmt: skip


def test_ssb_voter_survey_validation_pairs_select_the_same_slice() -> None:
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


def test_ssb_voter_survey_warns_about_its_traps() -> None:
    survey = "survey estimates in whole percents, not counted votes"
    traps = {
        "voters_by_sex": (survey, "ssb.statbank.storting", "'0' is the total", "NULL means"),
        "voters_by_age": (survey, "no total over age groups", "noise"),
        "voters_by_education": (survey, "no total over education levels"),
        "voters_by_income": (survey, "are totals", "NULL for voters under 30"),
        "voters_by_labour_status": (survey, "are totals", "2017 rows for women look wrong"),
        "voters_by_background": (survey, "are totals", "need Norwegian citizenship"),
        "important_issues": ("more than one issue", "not 100"),
        "voters_came_from": ("shares of the current party's voters", "'F00' is the total row", "every value is NULL"),
        "voters_went_to": ("shares of the previous party's voters", "'T00' is the total row", "not in this table"),
    }
    for name, table in _tables().items():
        assert table["rows_estimate"] > 0
        warnings = "\n".join(table["warnings"])
        for trap in traps[name]:
            assert trap in warnings, (name, trap)
