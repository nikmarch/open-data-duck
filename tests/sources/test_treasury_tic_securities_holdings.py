from __future__ import annotations

import re
from pathlib import Path

import duckdb

from odd.registry import load_registry
from odd.source_coverage import classify_source, load_plan, source_categories


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "treasury.tic.securities-holdings"
NAMESPACE = "odd.treasury_tic.latest"
BASE_URL = "https://ticdata.treasury.gov/resource-center/data-chart-center/tic/Documents/"
TABLES = {
    "foreign_holdings_us_lt_securities": "slt_table1.txt",
    "foreign_holdings_us_treasuries": "slt_table3.txt",
    "major_foreign_holders": "slt_table5.txt",
}
# Machine header rows (line 9 of tables 1 and 3) and the unpivoted table 5 shape.
PUBLISHED_COLUMNS = {
    "foreign_holdings_us_lt_securities": [
        "country", "country_code", "date",
        "for_lt_total_pos", "for_lt_total_net", "for_lt_total_valchg",
        "for_lt_treas_pos", "for_lt_treas_net", "for_lt_treas_valchg",
        "for_lt_agcy_pos", "for_lt_agcy_net", "for_lt_agcy_valchg",
        "for_lt_corp_pos", "for_lt_corp_net", "for_lt_corp_valchg",
        "for_lt_eqty_pos", "for_lt_eqty_net", "for_lt_eqty_valchg",
    ],
    "foreign_holdings_us_treasuries": [
        "country", "country_code", "date", "for_treas_pos", "for_treas_net",
        "for_lt_treas_pos", "for_lt_treas_net", "for_lt_treas_valchg", "for_st_treas_pos", "for_st_treas_net",
    ],
    "major_foreign_holders": ["country", "month", "holdings_billions"],
}
BLOCKED_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
    "getvariable", "current_setting", "duckdb_settings", "duckdb_secrets",
}


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _table(table_id: str) -> dict:
    return next(table for table in _source()["tables"] if table["id"] == table_id)


def test_treasury_tic_is_a_keyless_public_domain_text_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["license_url"] == "https://www.usa.gov/government-works"
    assert "Treasury International Capital" in source["attribution"]
    assert "public domain" in source["attribution"]
    assert "resolve_sql" not in source["release"]["latest"]
    assert source["discovery"]["namespace"] == NAMESPACE
    assert [table["id"] for table in source["tables"]] == list(TABLES)
    assert [table["ref"] for table in source["tables"]] == [f"{NAMESPACE}.{table_id}" for table_id in TABLES]
    for key in ("description", "homepage", "tags", "topics", "coverage", "cadence", "ai", "duckdb"):
        assert key not in source, key


def test_treasury_tic_discover_sql_has_no_blocked_tokens() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]

    assert ";" not in discover_sql.rstrip().rstrip(";")
    tokens = set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower()))
    assert not tokens & BLOCKED_TOKENS


def test_treasury_tic_discovery_reads_tab_delimited_text_with_explicit_skips() -> None:
    rows = duckdb.connect().execute(_source()["discovery"]["discover_sql"]).fetchall()

    assert [(row[0], row[1], row[3], row[4]) for row in rows] == [(name, "sql", None, None) for name in TABLES]
    paths = {row[0]: row[2] for row in rows}
    for name, filename in TABLES.items():
        path = paths[name]
        assert f"read_csv('{BASE_URL}{filename}', delim = '\\t'" in path
        assert "nullstr = ['n.a.', '']" in path
        assert ";" not in path
    for name in ("foreign_holdings_us_lt_securities", "foreign_holdings_us_treasuries"):
        assert "skip = 8, header = true" in paths[name]
        assert paths[name].endswith("WHERE country_code IS NOT NULL")
        assert re.findall(r"'([a-z_]+)': '[A-Z]+'", paths[name]) == PUBLISHED_COLUMNS[name]
    assert "skip = 5, header = true" in paths["major_foreign_holders"]
    assert "UNPIVOT (holdings_billions FOR month IN (COLUMNS(* EXCLUDE (Country))))" in paths["major_foreign_holders"]


def test_treasury_tic_paths_parse_a_tic_shaped_file(tmp_path: Path) -> None:
    """skip = 8 lands on the machine header; n.a. becomes NULL; footnotes are dropped."""
    sample = tmp_path / "slt_table3.txt"
    header = "\t".join(PUBLISHED_COLUMNS["foreign_holdings_us_treasuries"])
    # Upstream pads every line (titles, headers, definitions) to the full
    # 10-column width with tabs and uses CRLF line endings.
    lines = [
        "Table 3", "U.S. Treasuries", "millions", "of dollars", "source", "", "group", "Country",
        "\t".join(PUBLISHED_COLUMNS["foreign_holdings_us_treasuries"]),
        "Japan\t42609\t2023-12\t1137925\t-100\t925000\t5\t6\t212925\t-105",
        "Belgium\t13285\t2023-12\tn.a.\t1\t2\t3\t4\t5\t6",
        "",
        "for_treas_pos: 1 + 4",
    ]
    sample.write_bytes(
        "".join(line + "\t" * (9 - line.count("\t")) + "\r\n" for line in lines).encode("utf-8")
    )
    [path] = [
        row[2]
        for row in duckdb.connect().execute(_source()["discovery"]["discover_sql"]).fetchall()
        if row[0] == "foreign_holdings_us_treasuries"
    ]
    local = path.replace(BASE_URL + "slt_table3.txt", str(sample))
    rows = duckdb.connect().execute(f"SELECT country, country_code, for_treas_pos FROM ({local}) ORDER BY 2").fetchall()
    assert rows == [("Belgium", 13285, None), ("Japan", 42609, 1137925)]


def test_treasury_tic_validation_pairs_use_settled_periods() -> None:
    for table_id, filename in TABLES.items():
        table = _table(table_id)
        [validation] = table["validations"]
        assert validation["id"] == table["ref"]
        assert validation["release"] == "latest"
        assert validation["source_release_floats"] is True
        assert validation["compare"] == "exact"
        assert f"read_csv('{BASE_URL}{filename}', delim = '\\t'" in validation["direct_sql"]
        assert "INSTALL httpfs; LOAD httpfs;" in validation["direct_sql"]
        assert validation["odd_sql"].startswith("LOAD open_data_duck;\nATTACH ':memory:' AS odd (TYPE open_data_duck);\n")
        assert f"FROM {table['ref']}" in validation["odd_sql"]
        for sql in (validation["direct_sql"], validation["odd_sql"]):
            assert f"LIMIT {validation['limit']};" in sql
            if table_id != "major_foreign_holders":
                assert "WHERE country_code IN (42609, 41408) AND date = '2023-12'" in sql


def test_treasury_tic_columns_hints_are_published_columns() -> None:
    for table_id, columns in PUBLISHED_COLUMNS.items():
        hint = _table(table_id)["columns_hint"]
        assert set(hint) <= set(columns), table_id
        assert all(isinstance(value, str) for value in hint.values())


def test_treasury_tic_warnings_cover_custody_totals_units_and_layout() -> None:
    lt = "\n".join(_table("foreign_holdings_us_lt_securities")["warnings"]).casefold()
    assert "custodian" in lt
    assert "grand total" in lt
    assert "millions of usd" in lt
    assert "n.a." in lt
    assert "layout" in lt

    mfh = "\n".join(_table("major_foreign_holders")["warnings"]).casefold()
    assert "13 months" in mfh
    assert "billions of usd" in mfh


def test_treasury_tic_list_items_are_strings() -> None:
    for table in _source()["tables"]:
        for key in ("ask_for", "warnings"):
            items = table[key]
            assert isinstance(items, list) and items
            assert all(isinstance(item, str) and item.strip() for item in items), (table["id"], key)


def test_treasury_tic_is_classified_as_us_finance_fiscal() -> None:
    plan = load_plan(Path("docs/source-coverage.yml"))
    assert classify_source(SOURCE_ID, source_categories(SOURCE_ID), plan.classify) == ("finance-fiscal", "us-national")
