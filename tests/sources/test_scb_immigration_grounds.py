from __future__ import annotations

import json
import re
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import duckdb

from odd.registry import load_registry


SOURCE_ID = "scb.immigration-grounds"
NAMESPACE = "odd.scb_immigration.latest"
API = "https://statistikdatabasen.scb.se/api/v2/tables/"
DIMENSIONS = ["Bosattning", "Medbland", "Kon", "Tid"]
# table id -> (SCB table, year selection of each data request)
TABLES = {
    "immigration_grounds_2004_2024": ("TAB1614", ["to(2013)", "from(2014)"]),
    "immigration_grounds_2025": ("TAB6670", ["*"]),
}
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


def test_scb_immigration_grounds_is_a_cc0_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["categories"] == ["conflict-humanitarian", "demographics"]
    assert source["geography"] == [{"level": "country", "code": "SE"}]
    assert source["license_url"] == "https://creativecommons.org/publicdomain/zero/1.0/"
    assert all(scb_table in source["attribution"] for scb_table, _ in TABLES.values())
    assert source["discovery"]["namespace"] == NAMESPACE
    assert {name: table["ref"] for name, table in _tables().items()} == {name: f"{NAMESPACE}.{name}" for name in TABLES}


def test_scb_immigration_grounds_facades_request_every_code_without_the_sex_total() -> None:
    discover_sql = _source()["discovery"]["discover_sql"].rstrip().removesuffix(";")
    assert ";" not in discover_sql
    assert not set(re.findall(r"[a-z0-9_]+", discover_sql.lower())) & BLOCKED_TOKENS

    for name, sql in _facades().items():
        scb_table, years = TABLES[name]
        metadata_url, *data_urls = _urls(sql)
        assert metadata_url == f"{API}{scb_table}/metadata?lang=en"
        assert [_selection(url)["Tid"] for url in data_urls] == years
        for url in data_urls:
            assert url.startswith(f"{API}{scb_table}/data?")
            # A literal * makes DuckDB treat the URL as a glob.
            assert not set(url) & set("*[]")
            selection = _selection(url)
            assert (selection["Bosattning"], selection["Medbland"], selection["Kon"]) == ("*", "*", "1,2")
            # The CSV columns are renamed by position, so stub fixes their order.
            assert parse_qs(urlsplit(url).query)["stub"] == [",".join(DIMENSIONS)]


def test_scb_immigration_grounds_facades_label_codes_and_read_latin1(tmp_path: Path) -> None:
    metadata = tmp_path / "metadata.json"
    labels = {
        "Bosattning": {"00": "unknown", "51": "convention refugees"},
        "Medbland": {"NL": "Kingdom of the Netherlands ", "ÖOK": "unknown citizenship"},
    }
    dimension = {name: {"category": {"label": names}} for name, names in labels.items()}
    metadata.write_text(json.dumps({"dimension": dimension}, ensure_ascii=False), encoding="utf-8")

    for name, sql in _facades().items():
        metadata_url, *data_urls = _urls(sql)
        sql = sql.replace(metadata_url, str(metadata))
        for index, url in enumerate(data_urls):
            data = tmp_path / f"{name}_{index}.csv"
            rows = [
                '"Bosattning","Medbland","Kon","Tid","N"',
                f'"51","ÖOK","1","{2010 + index}",7',
                f'"00","NL","2","{2010 + index}",0',
                f'"new","ZZ","2","{2010 + index}",..',
            ]
            data.write_bytes("\r\n".join([*rows, ""]).encode("latin-1"))
            sql = sql.replace(url, str(data))
        result = duckdb.connect().sql(f"SELECT * FROM ({sql}) ORDER BY year, ground_code DESC")

        hints = _tables()[name]["columns_hint"]
        assert result.columns == list(hints)
        for column, column_type in zip(result.columns, result.types, strict=True):
            assert f"({column_type})" in hints[column]
        # Leading zeros stay, a published 0 stays 0, and a code without a label keeps its row.
        assert result.fetchall() == [
            row
            for index in range(len(data_urls))
            for row in (
                (2010 + index, "new", None, "ZZ", None, "women", None),
                (2010 + index, "51", "convention refugees", "ÖOK", "unknown citizenship", "men", 7),
                (2010 + index, "00", "unknown", "NL", "Kingdom of the Netherlands", "women", 0),
            )
        ]


def test_scb_immigration_grounds_validation_pairs_select_the_same_slice() -> None:
    for name, table in _tables().items():
        [validation] = table["validations"]
        direct_sql, odd_sql = validation["direct_sql"], validation["odd_sql"]
        assert validation["id"] == table["ref"]
        assert validation["compare"] == "exact"
        assert f"FROM {table['ref']}\n" in odd_sql

        [url] = _urls(direct_sql)
        assert url.startswith(f"{API}{TABLES[name][0]}/data?")
        selection = {dimension: values.split(",") for dimension, values in _selection(url).items()}
        assert selection["Kon"] == ["1", "2"]
        for dimension, column in (("Bosattning", "ground_code"), ("Medbland", "citizenship_code")):
            assert f"{column} IN ({', '.join(repr(value) for value in selection[dimension])})" in odd_sql
        assert f"year IN ({', '.join(selection['Tid'])})" in odd_sql
        assert validation["limit"] == len(selection["Bosattning"]) * len(selection["Medbland"]) * 2 * len(selection["Tid"])
        assert direct_sql[direct_sql.index("ORDER BY") :] == odd_sql[odd_sql.index("ORDER BY") :]


def test_scb_immigration_grounds_warns_about_its_traps() -> None:
    shared = ("Denmark, Finland, Iceland and Norway", "fewer than 20 immigrants", "year of registration")
    traps = {
        "immigration_grounds_2004_2024": ("no total rows", "Since 1 May 2014", "'51' alone is too low"),
        "immigration_grounds_2025": ("Leave both out when you sum", "small random changes"),
    }
    for name, table in _tables().items():
        assert table["rows_estimate"] > 0
        warnings = "\n".join(table["warnings"])
        for trap in (*shared, *traps[name]):
            assert trap in warnings
