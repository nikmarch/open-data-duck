from __future__ import annotations

import json
import re
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import duckdb

from odd.registry import load_registry


SOURCE_ID = "scb.european-elections"
NAMESPACE = "odd.scb_european_elections.latest"
API = "https://statistikdatabasen.scb.se/api/v2/tables/"
ELECTIONS = [1995, 1999, 2004, 2009, 2014, 2019, 2024]
# table id -> (SCB table, stub dimensions, facade columns)
TABLES = {
    "ep_results": (
        "TAB1100",
        ["Region", "Partimm", "Tid"],
        {"region_code": "VARCHAR", "party_code": "VARCHAR", "election_year": "INTEGER", "votes": "BIGINT", "vote_share": "DOUBLE"},
    ),
    "ep_turnout": ("TAB2791", ["Region", "Tid"], {"region_code": "VARCHAR", "election_year": "INTEGER", "turnout": "DOUBLE"}),
    "ep_seats": ("TAB2784", ["Parti", "Tid"], {"party_code": "VARCHAR", "election_year": "INTEGER", "seats": "BIGINT"}),
}
# Words the native source SQL policy rejects, also inside string literals.
BLOCKED_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
}  # fmt: skip
PXWEB_MAX_DATA_CELLS = 150_000


def _source() -> dict:
    return next(source for source in load_registry(Path("registry/sources.yml"))["sources"] if source["id"] == SOURCE_ID)


def _tables() -> dict[str, dict]:
    return {table["id"]: table for table in _source()["tables"]}


def _facades() -> dict[str, tuple[str, dict]]:
    rows = duckdb.connect().execute(_source()["discovery"]["discover_sql"]).fetchall()
    assert [(name, reader, layer) for name, reader, _, layer, _ in rows] == [(name, "read_csv", None) for name in TABLES]
    return {name: (path, json.loads(options)) for name, _, path, _, options in rows}


def _selection(url: str) -> dict[str, str]:
    query = parse_qs(urlsplit(url).query)
    return {key[len("valueCodes[") : -1]: value for key, [value] in query.items() if key.startswith("valueCodes[")}


def test_scb_european_elections_is_a_cc0_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["categories"] == ["elections"]
    assert source["geography"] == [{"level": "country", "code": "SE"}]
    assert source["license_url"] == "https://creativecommons.org/publicdomain/zero/1.0/"
    assert "Statistics Sweden" in source["authority"] and "Valmyndigheten" in source["authority"]
    assert all(scb_table in source["attribution"] for scb_table, _, _ in TABLES.values()) and "CC0" in source["attribution"]
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["release"]["latest"]["method"] == "static-pxwebapi-v2-csv-query"
    assert source["release"]["latest"]["url"] == _facades()["ep_results"][0]
    assert source["discovery"]["namespace"] == NAMESPACE
    assert {name: table["ref"] for name, table in _tables().items()} == {name: f"{NAMESPACE}.{name}" for name in TABLES}


def test_scb_european_elections_facades_read_each_table_in_one_latin1_request() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]
    assert ";" not in discover_sql
    assert not set(re.findall(r"[a-z0-9_]+", discover_sql.lower())) & BLOCKED_TOKENS

    for name, (url, options) in _facades().items():
        scb_table, dimensions, columns = TABLES[name]
        assert url.startswith(f"{API}{scb_table}/data?")
        # A literal * makes DuckDB treat the URL as a glob; brackets must stay encoded too.
        assert not set(url) & set("*[]")
        query = parse_qs(urlsplit(url).query)
        assert query["outputFormat"] == ["csv"] and query["outputFormatParams"] == ["UseCodes"]
        # Every dimension is a full wildcard; the CSV columns are renamed by position, so stub fixes their order.
        assert _selection(url) == {dimension: "*" for dimension in [*dimensions, "ContentsCode"]}
        assert query["stub"] == [",".join(dimensions)] and query["heading"] == ["ContentsCode"]
        assert options == {"header": True, "nullstr": "..", "encoding": "latin-1", "columns": columns}
        assert list(_tables()[name]["columns_hint"]) == list(columns)
        for column, column_type in columns.items():
            assert f"({column_type})" in _tables()[name]["columns_hint"][column]

    # Sweden + 290 municipalities x 14 party codes x 7 elections x 2 measures fits one request.
    assert 291 * 14 * len(ELECTIONS) * 2 < PXWEB_MAX_DATA_CELLS


def test_scb_european_elections_facades_keep_codes_and_null_dots(tmp_path: Path) -> None:
    # The SCB CSV as served: stub dimensions first, then one column per ContentsCode, latin-1 bytes.
    fixtures = {
        "ep_results": (
            ['"Region","Partimm","Tid","ME0109Z0","ME0109Z1"', '"0180","ÖVRIGA","2024",7,0.5', '"0180","SD","2009",..,..'],
            [("0180", "ÖVRIGA", 2024, 7, 0.5), ("0180", "SD", 2009, None, None)],
        ),
        "ep_turnout": (
            ['"Region","Tid","ME0109AC"', '"0180","2024",63.4', '"0330","1995",0.0'],
            [("0180", 2024, 63.4), ("0330", 1995, 0.0)],
        ),
        "ep_seats": (
            ['"Parti","Tid","ME0109A2"', '"ÖVRIGA","2024",0', '"S","1995",7'],
            [("ÖVRIGA", 2024, 0), ("S", 1995, 7)],
        ),
    }
    for name, (_, options) in _facades().items():
        rows, expected = fixtures[name]
        data = tmp_path / f"{name}.csv"
        data.write_bytes("\r\n".join([*rows, ""]).encode("latin-1"))
        columns = ", ".join(f"'{column}': '{column_type}'" for column, column_type in options["columns"].items())
        result = duckdb.connect().sql(
            f"SELECT * FROM read_csv('{data}', header = {options['header']}, nullstr = '{options['nullstr']}', "
            f"encoding = '{options['encoding']}', columns = {{{columns}}}) ORDER BY election_year DESC"
        )
        assert result.columns == list(TABLES[name][2])
        assert [str(column_type) for column_type in result.types] == list(TABLES[name][2].values())
        # Leading zeros and the latin-1 code stay, the year is an integer, and '..' becomes NULL.
        assert result.fetchall() == expected


def test_scb_european_elections_validation_pairs_select_the_same_slice() -> None:
    for name, table in _tables().items():
        scb_table, dimensions, columns = TABLES[name]
        [validation] = table["validations"]
        direct_sql, odd_sql = validation["direct_sql"], validation["odd_sql"]
        assert validation["id"] == table["ref"]
        assert validation["release"] == "latest" and validation["source_release_floats"] is True
        assert validation["compare"] == "exact"
        assert f"FROM {table['ref']}\n" in odd_sql
        assert "read_csv" not in odd_sql
        assert f"SELECT {', '.join(columns)}\n" in odd_sql

        [url] = re.findall(r"'(https://[^']+)'", direct_sql)
        assert url.startswith(f"{API}{scb_table}/data?")
        assert not set(url) & set("*[]")
        assert parse_qs(urlsplit(url).query)["stub"] == [",".join(dimensions)]
        assert "nullstr = '..'" in direct_sql and "encoding = 'latin-1'" in direct_sql
        selection = {dimension: values.split(",") for dimension, values in _selection(url).items()}
        assert selection.pop("ContentsCode") == ["*"]
        years = selection.pop("Tid")
        assert all(int(year) in ELECTIONS for year in years)
        assert f"election_year IN ({', '.join(years)})" in odd_sql
        expected_rows = len(years)
        for dimension, values in selection.items():
            column = "region_code" if dimension == "Region" else "party_code"
            if values == ["*"]:
                assert column not in odd_sql.split("WHERE", 1)[1].split("ORDER BY", 1)[0]
                expected_rows *= 12  # every party code in the seats table
            else:
                assert f"{column} IN ({', '.join(repr(value) for value in values)})" in odd_sql
                expected_rows *= len(values)
        assert validation["limit"] == expected_rows
        order_by = re.search(r"ORDER BY (.+)\n", odd_sql)
        assert order_by and validation["order_by"] == order_by.group(1).split(", ")
        assert direct_sql[direct_sql.index("ORDER BY") :] == odd_sql[odd_sql.index("ORDER BY") :]


def test_scb_european_elections_warns_about_its_traps() -> None:
    shared = ("percent-encoded", "HEAD with 405", "encoding = 'latin-1'", "150,000 data cells", "Smoke sample on 2027-01-01")
    traps = {
        "ep_results": ("'00' is the whole of Sweden", "'OGILTIGA'", "'VALSKOLKARE'", "share of valid votes", "not listed separately", "Nykvarn ('0140')"),
        "ep_turnout": ("Never average municipal rates", "0.0, not NULL", "much lower than in Riksdag elections"),
        "ep_seats": ("There is no Sweden total row", "22 in 1995", "21 in 2024", "'ÖVRIGA' is 0"),
    }
    for name, table in _tables().items():
        assert table["rows_estimate"] > 0 and table["rows_basis"] == "full"
        assert table["ask_for"]
        warnings = "\n".join(table["warnings"])
        for trap in (*shared, *traps[name]):
            assert trap in warnings, (name, trap)
    for code in ("ÖVRIGA", "OGILTIGA", "VALSKOLKARE", "JL", "PP", "FI", "SD"):
        assert code in _tables()["ep_results"]["columns_hint"]["party_code"]
