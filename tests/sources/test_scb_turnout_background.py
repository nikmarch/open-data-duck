from __future__ import annotations

import json
import re
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import duckdb

from odd.registry import load_registry
from odd.source_sql_policy import check_source_sql


SOURCE_ID = "scb.turnout-background"
NAMESPACE = "odd.scb_turnout.latest"
API = "https://statistikdatabasen.scb.se/api/v2/tables/"
DIMENSIONS = ["Region", "Kon", "BakgrVar", "Tid"]
# table id -> (SCB table, election years, groupings)
COMMON_GROUPINGS = ("age", "education", "country_of_birth", "income", "first_time")
TABLES = {
    "riksdag_turnout": ("TAB5107", ["2018", "2022"], COMMON_GROUPINGS),
    "regional_turnout": ("TAB5421", ["2018", "2022"], (*COMMON_GROUPINGS, "citizenship")),
    "municipal_turnout": ("TAB5422", ["2018", "2022"], (*COMMON_GROUPINGS, "citizenship")),
    "ep_turnout_background": ("TAB690", ["2019", "2024"], COMMON_GROUPINGS),
}
COLUMNS = [
    "election_year", "region_code", "region", "sex_code", "sex", "grouping", "group_code", "group_label",
    "is_total", "eligible_voters", "turnout_percent",
]  # fmt: skip
# BakgrVar code -> grouping, as the facade classifies it.
GROUPINGS = {
    **dict.fromkeys(["18-29", "30-49", "50-64", "65+", "samald"], "age"),
    **dict.fromkeys(["forgymn", "gymn", "eftergymn", "samutb"], "education"),
    **dict.fromkeys(["inrfodd", "utrfodd", "samiu"], "country_of_birth"),
    **dict.fromkeys(["svmedb", "utlmed", "sammed"], "citizenship"),
    **dict.fromkeys(["0-20", "21-40", "41-60", "61-80", "81-100", "samink"], "income"),
    **dict.fromkeys(["förstagang", "ejförsta", "samväljare"], "first_time"),
}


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


def test_scb_turnout_background_is_a_cc0_election_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["categories"] == ["elections"]
    assert source["geography"] == [{"level": "country", "code": "SE"}]
    assert source["license_url"] == "https://creativecommons.org/publicdomain/zero/1.0/"
    assert all(scb_table in source["attribution"] for scb_table, _, _ in TABLES.values())
    assert source["discovery"]["namespace"] == NAMESPACE
    assert {name: table["ref"] for name, table in _tables().items()} == {name: f"{NAMESPACE}.{name}" for name in TABLES}


def test_scb_turnout_background_facades_read_each_table_in_one_request() -> None:
    discover_sql = _source()["discovery"]["discover_sql"].rstrip().removesuffix(";")
    assert ";" not in discover_sql

    for name, sql in _facades().items():
        assert check_source_sql(SOURCE_ID, sql) is True
        scb_table, _, _ = TABLES[name]
        [metadata_url, data_url] = _urls(sql)
        assert metadata_url == f"{API}{scb_table}/metadata?lang=en"
        assert data_url.startswith(f"{API}{scb_table}/data?")
        # A literal * makes DuckDB treat the URL as a glob.
        assert not set(data_url) & set("*[]")
        selection = _selection(data_url)
        assert {selection[dimension] for dimension in DIMENSIONS} == {"*"}
        # The CSV columns are renamed by position, so stub fixes their order.
        assert parse_qs(urlsplit(data_url).query)["stub"] == [",".join(DIMENSIONS)]


def test_scb_turnout_background_facades_label_codes_and_classify_groups(tmp_path: Path) -> None:
    metadata = tmp_path / "metadata.json"
    labels = {
        "Region": {"00": "Sweden", "0180": "Stockholm", "20LG": "Region Dalarna "},
        "BakgrVar": {"utrfodd": "foreign born", "samink": "all income by percentiles", "förstagang": "first-time voters"},
    }
    dimension = {name: {"category": {"label": names}} for name, names in labels.items()}
    metadata.write_text(json.dumps({"dimension": dimension}, ensure_ascii=False), encoding="utf-8")
    data = tmp_path / "data.csv"
    rows = [
        '"Region","Kon","BakgrVar","Tid","N","P"',
        '"0180","1+2","utrfodd","2022",146295,69',
        '"00","1","samink","2018",3700000,88',
        '"20LG","2","förstagang","2022",..,..',
        '"0481","1","0-20","2022",..,..',
        '"0481","2","new","2022",5,50',
    ]
    data.write_bytes("\r\n".join([*rows, ""]).encode("latin-1"))

    for name, sql in _facades().items():
        metadata_url, data_url = _urls(sql)
        sql = sql.replace(metadata_url, str(metadata)).replace(data_url, str(data))
        result = duckdb.connect().sql(f"SELECT * FROM ({sql}) ORDER BY election_year, region_code, sex_code")

        hints = _tables()[name]["columns_hint"]
        assert result.columns == COLUMNS == list(hints)
        for column, column_type in zip(result.columns, result.types, strict=True):
            assert f"({column_type})" in hints[column]
        # Leading zeros stay, '..' is NULL, a code without a label keeps its row, and totals are flagged.
        assert result.fetchall() == [
            (2018, "00", "Sweden", "1", "men", "income", "samink", "all income by percentiles", True, 3700000, 88),
            (2022, "0180", "Stockholm", "1+2", "total", "country_of_birth", "utrfodd", "foreign born", False, 146295, 69),
            (2022, "0481", None, "1", "men", "income", "0-20", None, False, None, None),
            (2022, "0481", None, "2", "women", None, "new", None, False, 5, 50),
            (2022, "20LG", "Region Dalarna", "2", "women", "first_time", "förstagang", "first-time voters", False, None, None),
        ]


def test_scb_turnout_background_facades_classify_every_documented_code() -> None:
    for name, sql in _facades().items():
        _, _, groupings = TABLES[name]
        hint = _tables()[name]["columns_hint"]["group_code"]
        codes = re.findall(r"'([^']+)'", hint)
        assert set(codes) == {code for code, grouping in GROUPINGS.items() if grouping in groupings}
        for code in codes:
            # The classifying CASE must name each documented code literally.
            assert f"'{code}'" in sql
        assert set(re.findall(r"'([a-z_]+)'", _tables()[name]["columns_hint"]["grouping"])) == set(groupings)


def test_scb_turnout_background_validation_pairs_select_the_same_slice() -> None:
    for name, table in _tables().items():
        [validation] = table["validations"]
        direct_sql, odd_sql = validation["direct_sql"], validation["odd_sql"]
        assert validation["id"] == table["ref"]
        assert validation["compare"] == "exact"
        assert f"FROM {table['ref']}\n" in odd_sql

        [url] = _urls(direct_sql)
        assert url.startswith(f"{API}{TABLES[name][0]}/data?")
        assert not set(url) & set("*[]+")
        selection = {dimension: values.split(",") for dimension, values in _selection(url).items()}
        assert selection["Kon"] == ["1+2"]
        assert "sex_code = '1+2'" in odd_sql
        for dimension, column in (("Region", "region_code"), ("BakgrVar", "group_code")):
            assert f"{column} IN ({', '.join(repr(value) for value in selection[dimension])})" in odd_sql
        assert selection["Tid"] == TABLES[name][1]
        assert f"election_year IN ({', '.join(selection['Tid'])})" in odd_sql
        assert validation["limit"] == len(selection["Region"]) * len(selection["BakgrVar"]) * len(selection["Tid"])
        assert direct_sql[direct_sql.index("ORDER BY") :] == odd_sql[odd_sql.index("ORDER BY") :]


def test_scb_turnout_background_warns_about_its_traps() -> None:
    shared = ("Pick one grouping", "Never sum across levels", "income percentile bands", "do not add up")
    traps = {
        "riksdag_turnout": ("Only Swedish citizens", "number in 1000s", "no 2026 election"),
        "regional_turnout": ("Foreign citizens who may vote", "Gotland", "no 2026 election"),
        "municipal_turnout": ("Foreign citizens who may vote", "number in 1000s", "no 2026 election"),
        "ep_turnout_background": ("Only Swedish citizens", "99.3 percent"),
    }
    for name, table in _tables().items():
        assert table["rows_estimate"] > 0
        warnings = "\n".join(table["warnings"])
        for trap in (*shared, *traps[name]):
            assert trap in warnings
