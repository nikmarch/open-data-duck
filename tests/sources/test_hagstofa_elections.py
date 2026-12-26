from __future__ import annotations

import json
import re
from pathlib import Path

import duckdb

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "hagstofa.elections"
NAMESPACE = "odd.hagstofa_elections.latest"
BASE_URL = "https://px.hagstofa.is/pxen/api/v1/en/Ibuar/kosningar/althingi/althurslit/"
ALL = {"filter": "all", "values": ["*"]}
# table id -> (PxWeb table, third dimension)
TABLES = {
    "althingi_results": ("KOS02121.px", "Year"),
    "althingi_results_by_constituency_2024": ("KOS02018.px", "Constituency"),
}


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _tables() -> dict[str, dict]:
    return {table["id"]: table for table in _source()["tables"]}


def _discovery_rows() -> dict[str, tuple]:
    discover_sql = _source()["discovery"]["discover_sql"].rstrip().rstrip(";")
    # The native validator rejects any semicolon before the terminator.
    assert ";" not in discover_sql
    return {row[0]: row for row in duckdb.connect().execute(discover_sql).fetchall()}


def _post_query(sql: str) -> list[dict]:
    match = re.search(r"'(\{\"query\":.*?\})'\s*\)", sql, re.S)
    assert match is not None, sql
    return json.loads(match.group(1))["query"]


def test_hagstofa_elections_is_a_cc_by_pxweb_v1_post_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["categories"] == ["elections"]
    assert source["geography"] == [{"level": "country", "code": "IS"}]
    assert source["license_url"] == "https://www.statice.is/publications/open-data-access/"
    assert "CC BY 4.0" in source["attribution"]
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["release"]["latest"] == {"method": "static-pxweb-v1-post-query", "url": BASE_URL}
    assert source["discovery"]["namespace"] == NAMESPACE
    assert {table["id"]: table["ref"] for table in source["tables"]} == {
        table_id: f"{NAMESPACE}.{table_id}" for table_id in TABLES
    }


def test_hagstofa_elections_facades_read_the_whole_cube_and_join_live_labels() -> None:
    rows = _discovery_rows()
    assert list(rows) == list(TABLES)
    for table_id, (px_table, third_dimension) in TABLES.items():
        _, reader, path = rows[table_id]
        assert reader == "sql"
        # Labels (GET) and data (POST) come from the same table.
        assert path.count(f"'{BASE_URL}{px_table}'") == 2
        # A dimension left out of the POST could collapse to its total.
        dimensions = ["Category", "Political organisation", third_dimension]
        assert _post_query(path) == [{"code": code, "selection": ALL} for code in dimensions]
        for dimension in dimensions:
            assert f".variable = '{dimension}'" in path
        # The measure column is the table title, which changes with every election.
        assert "Results of general elections" not in path
        assert "value)\n" in path


def test_hagstofa_elections_validation_pairs_select_the_same_columns() -> None:
    def projection(sql: str) -> list[str]:
        start = sql.index("\nSELECT ") + len("\nSELECT ")
        return [part.strip().split(" AS ")[-1] for part in sql[start : sql.index("\nFROM ", start)].split(",")]

    for table_id, (px_table, _) in TABLES.items():
        table = _tables()[table_id]
        [validation] = table["validations"]
        direct_sql, odd_sql = validation["direct_sql"], validation["odd_sql"]

        assert validation["id"] == table["ref"]
        assert f"FROM {table['ref']}\n" in odd_sql
        assert f"'{BASE_URL}{px_table}'" in direct_sql
        assert "odd." not in direct_sql
        assert projection(direct_sql) == projection(odd_sql)
        assert set(projection(odd_sql)) <= set(table["columns_hint"])
        assert direct_sql[direct_sql.index("\nORDER BY ") :] == odd_sql[odd_sql.index("\nORDER BY ") :]


def test_hagstofa_elections_warns_about_totals_units_and_mismatched_codes() -> None:
    tables = _tables()
    for table in tables.values():
        warnings = "\n".join(table["warnings"])
        assert table["rows_estimate"] > 0
        for trap in ("mixes three units", "never on category_code", "212,428", "212,470", "Responsible Future"):
            assert trap in warnings
    assert "party_code '0' (Total)" in "\n".join(tables["althingi_results"]["warnings"])
    assert "constituency_code 'AL'" in "\n".join(tables["althingi_results_by_constituency_2024"]["warnings"])
