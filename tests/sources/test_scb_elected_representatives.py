from __future__ import annotations

import json
import re
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import duckdb

from odd.registry import load_registry


SOURCE_ID = "scb.elected-representatives"
NAMESPACE = "odd.scb_representatives.latest"
API = "https://statistikdatabasen.scb.se/api/v2/tables/"
# table id -> (SCB table, query dimensions in stub order, labelled dimensions)
TABLES = {
    "riksdag_elected": ("TAB3531", ["Region", "Parti", "Kon", "Tid"], ["Region", "Parti"]),
    "regional_elected": ("TAB2589", ["Region", "Parti", "Kon", "Tid"], ["Region", "Parti"]),
    "municipal_elected": ("TAB1970", ["Region", "Parti", "Kon", "Tid"], ["Region", "Parti"]),
    "municipal_candidates_profile": ("TAB5597", ["Kon", "Parti", "BakgrVar", "Tid"], ["Parti", "BakgrVar"]),
}
ELECTED = [name for name in TABLES if name.endswith("_elected")]
# Words the native source SQL policy rejects, also inside string literals.
BLOCKED_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
}  # fmt: skip


def _source() -> dict:
    return next(source for source in load_registry(Path("registry/sources.yml"))["sources"] if source["id"] == SOURCE_ID)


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


def test_scb_elected_representatives_is_a_cc0_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["categories"] == ["elections"]
    assert source["geography"] == [{"level": "country", "code": "SE"}]
    assert source["license_url"] == "https://creativecommons.org/publicdomain/zero/1.0/"
    assert all(scb_table in source["attribution"] for scb_table, _, _ in TABLES.values())
    assert source["discovery"]["namespace"] == NAMESPACE
    assert {name: table["ref"] for name, table in _tables().items()} == {name: f"{NAMESPACE}.{name}" for name in TABLES}


def test_scb_elected_representatives_facades_read_each_table_once() -> None:
    discover_sql = _source()["discovery"]["discover_sql"].rstrip().removesuffix(";")
    assert ";" not in discover_sql
    assert not set(re.findall(r"[a-z0-9_]+", discover_sql.lower())) & BLOCKED_TOKENS

    for name, sql in _facades().items():
        scb_table, dimensions, _ = TABLES[name]
        [metadata_url, data_url] = _urls(sql)
        assert metadata_url == f"{API}{scb_table}/metadata?lang=en"
        assert data_url.startswith(f"{API}{scb_table}/data?")
        # A literal * makes DuckDB treat the URL as a glob.
        assert not set(data_url) & set("*[]")
        selection = _selection(data_url)
        assert set(selection) == {*dimensions, "ContentsCode"}
        # The elected tables have no sex total; the candidate table keeps its 010 total as a row.
        assert selection["Kon"] == ("*" if name == "municipal_candidates_profile" else "1,2")
        assert all(selection[dimension] == "*" for dimension in dimensions if dimension != "Kon")
        # The CSV columns are renamed by position, so stub fixes their order.
        assert parse_qs(urlsplit(data_url).query)["stub"] == [",".join(dimensions)]


def test_scb_elected_representatives_facades_label_codes_and_read_latin1(tmp_path: Path) -> None:
    labels = {
        "Region": {"VR00": "Sweden", "00L": "All regions", "0180": "Stockholm", "12LG": "Malmöhus county council "},
        "Parti": {"S": "The Social Democratic Party", "ÖVRIGA": "Other Parties", "TOTALT": "total"},
        "BakgrVar": {"65+": "65+ years", "samink": "all income by percentiles", "utrfodd": "foreign born"},
    }
    metadata = tmp_path / "metadata.json"
    dimension = {name: {"category": {"label": names}} for name, names in labels.items()}
    metadata.write_text(json.dumps({"dimension": dimension}, ensure_ascii=False), encoding="utf-8")

    for name, sql in _facades().items():
        [metadata_url, data_url] = _urls(sql)
        data = tmp_path / f"{name}.csv"
        if name in ELECTED:
            rows = [
                '"Region","Parti","Kon","Tid","N"',
                '"0180","ÖVRIGA","2","2022",3',
                '"12LG","S","1","1982",0',
                '"new","ZZ","2","1982",..',
            ]
        else:
            rows = [
                '"Kon","Parti","BakgrVar","Tid","A","B","C","D","E","F","G","H"',
                '"010","TOTALT","samink","2022",52013,100,..,100,12597,100,..,100',
                '"030","ÖVRIGA","65+","1991",169,3,-22,23,37,2,-23,17',
                '"020","S","new","1991",..,..,..,..,..,..,..,..',
            ]
        data.write_bytes("\r\n".join([*rows, ""]).encode("latin-1"))
        sql = sql.replace(metadata_url, str(metadata)).replace(data_url, str(data))
        result = duckdb.connect().sql(f"SELECT * FROM ({sql}) ORDER BY election_year, elected NULLS FIRST")

        hints = _tables()[name]["columns_hint"]
        assert result.columns == list(hints)
        for column, column_type in zip(result.columns, result.types, strict=True):
            assert f"({column_type})" in hints[column]
        # Leading zeros stay, a published 0 stays 0, and a code without a label keeps its row.
        if name in ELECTED:
            assert result.fetchall() == [
                (1982, "new", None, "ZZ", None, "women", None),
                (1982, "12LG", "Malmöhus county council", "S", "The Social Democratic Party", "men", 0),
                (2022, "0180", "Stockholm", "ÖVRIGA", "Other Parties", "women", 3),
            ]
        else:
            assert result.fetchall() == [
                (1991, "men", "S", "The Social Democratic Party", None, "new", None, *[None] * 8),
                (1991, "women", "ÖVRIGA", "Other Parties", "age", "65+", "65+ years", 169, 3.0, -22.0, 23.0, 37, 2.0, -23.0, 17.0),
                (2022, "total", "TOTALT", "total", "income", "samink", "all income by percentiles", 52013, 100.0, None, 100.0, 12597, 100.0, None, 100.0),
            ]


def test_scb_elected_representatives_groups_every_background_code() -> None:
    hint = _tables()["municipal_candidates_profile"]["columns_hint"]["background_code"]
    case = _facades()["municipal_candidates_profile"].split("END AS background_group")[0].split("CASE")[-1]
    grouped = {code for codes in re.findall(r"IN \(([^)]+)\)", case) for code in re.findall(r"'([^']+)'", codes)}
    groups = set(re.findall(r"THEN '([^']+)'", case))
    documented = set(re.findall(r"'([^']+)'", hint))
    assert grouped == documented
    assert len(grouped) == 27
    assert groups == {"age", "children", "family", "education", "birthplace", "income"}
    for group in groups:
        assert f"{group}:" in hint


def test_scb_elected_representatives_validation_pairs_select_the_same_slice() -> None:
    for name, table in _tables().items():
        [validation] = table["validations"]
        direct_sql, odd_sql = validation["direct_sql"], validation["odd_sql"]
        assert validation["id"] == table["ref"]
        assert validation["compare"] == "exact"
        assert f"FROM {table['ref']}\n" in odd_sql

        [url] = _urls(direct_sql)
        scb_table, _, _ = TABLES[name]
        assert url.startswith(f"{API}{scb_table}/data?")
        selection = {dimension: values.replace("%2B", "+").split(",") for dimension, values in _selection(url).items()}
        assert f"election_year IN ({', '.join(selection['Tid'])})" in odd_sql
        if name in ELECTED:
            assert selection["Kon"] == ["1", "2"]
            columns = (("Region", "region_code"), ("Parti", "party_code"))
            rows = 2
        else:
            assert selection["Kon"] == ["020", "030"]
            assert "sex IN ('men', 'women')" in odd_sql
            columns = (("Parti", "party_code"), ("BakgrVar", "background_code"))
            rows = 2
        for dimension, column in columns:
            assert f"{column} IN ({', '.join(repr(value) for value in selection[dimension])})" in odd_sql
            rows *= len(selection[dimension])
        assert validation["limit"] == rows * len(selection["Tid"])
        assert direct_sql[direct_sql.index("ORDER BY") :] == odd_sql[odd_sql.index("ORDER BY") :]


def test_scb_elected_representatives_warns_about_its_traps() -> None:
    shared = ("ends with the 2022 election", "30 requests per 10 seconds")
    traps = {
        "riksdag_elected": ("'VR00' is already the Sweden total", "0 means no seat, not missing data", "redrawn for 1994"),
        "regional_elected": ("'00L' is already the total", "0 means no seat, not missing data", "Gotland has no regional council"),
        "municipal_elected": ("'00' is already the Sweden total", "0 means no seat, not missing data", "local parties"),
        "municipal_candidates_profile": ("counts everyone twelve times", "'L' here but 'FP'", "percentiles of the eligible voters"),
    }
    for name, table in _tables().items():
        assert table["rows_estimate"] > 0
        warnings = "\n".join(table["warnings"])
        for trap in (*shared, *traps[name]):
            assert trap in warnings
