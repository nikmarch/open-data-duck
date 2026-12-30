from __future__ import annotations

import re
from pathlib import Path

import duckdb

from odd.registry import load_registry


SOURCE_ID = "nso_mn.crime"
NAMESPACE = "odd.nso_mn.latest"
BASE_URL = "https://data.1212.mn/api/v1/en/NSO/Society,%20development/Law%20and%20crime/"
# table id -> (PxWeb table, facade columns)
TABLES = {
    "recorded_crimes_by_soum": (
        "DT_NSO_2300_046V1.px",
        ["region_code", "region", "crime_code", "crime", "year", "recorded_crimes"],
    ),
    "crime_victims_annual": (
        "DT_NSO_2300_035V201.px",
        ["victim_group_code", "victim_group", "crime_code", "crime", "year", "victims"],
    ),
    "crime_circumstances_monthly": (
        "DT_NSO_2300_044V1.px",
        ["circumstance_code", "circumstance", "region_code", "region", "month", "crimes_year_to_date"],
    ),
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


def _discovered() -> list[tuple[str, str, str]]:
    return duckdb.connect().execute(_source()["discovery"]["discover_sql"]).fetchall()


def _normalize(sql: str) -> str:
    return re.sub(r"\s+", " ", sql).strip()


def test_nso_mn_crime_is_a_cc_by_pxweb_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["categories"] == ["crime-justice"]
    assert source["geography"] == [{"level": "country", "code": "MN"}]
    assert source["license_url"] == "https://www.1212.mn/en/terms_of_use"
    assert "CC BY 4.0" in source["attribution"]
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["release"]["latest"] == {"method": "static-pxweb-v1-post-query", "url": BASE_URL}
    assert source["discovery"]["namespace"] == NAMESPACE
    assert list(_tables()) == list(TABLES)


def test_nso_mn_crime_facades_join_labels_from_the_same_table() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]
    assert not set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower())) & BLOCKED_TOKENS
    assert discover_sql.count(";") == 1

    rows = _discovered()
    assert [(name, reader) for name, reader, _ in rows] == [(name, "sql") for name in TABLES]
    for name, _, sql in rows:
        px_table, columns = TABLES[name]
        # Codes differ between tables, so labels must come from the table being read.
        assert set(re.findall(r"https://[^']+", sql)) == {BASE_URL + px_table}
        # A code missing from the metadata must surface as a NULL label, not a dropped row.
        assert sql.count("LEFT JOIN") == sql.count("JOIN") == 3
        select_list = _normalize(sql).split(" FROM open_data_pxweb_v1_post(")[0].rsplit("SELECT ", 1)[1]
        assert re.findall(r" AS (\w+)", select_list) == columns


def test_nso_mn_crime_validation_pairs_match_the_facade() -> None:
    discovered = {name: sql for name, _, sql in _discovered()}
    for table_id, table in _tables().items():
        ref = f"{NAMESPACE}.{table_id}"
        assert table["ref"] == ref
        assert table["rows_estimate"] > 0
        assert list(table["columns_hint"]) == TABLES[table_id][1]

        (validation,) = table["validations"]
        assert validation["id"] == ref
        assert validation["compare"] == "exact"
        direct_sql, odd_sql = validation["direct_sql"], validation["odd_sql"]
        assert f"FROM {ref}\n" in odd_sql
        assert "odd." not in direct_sql
        # The direct control is the facade query plus the filter.
        query = direct_sql[direct_sql.index("WITH meta") : direct_sql.rindex("\nWHERE ")]
        assert _normalize(query) == _normalize(discovered[table_id])
        assert direct_sql[direct_sql.index("ORDER BY") :] == odd_sql[odd_sql.index("ORDER BY") :]


def test_nso_mn_crime_warnings_cover_the_pitfalls() -> None:
    warnings = {table_id: "\n".join(table["warnings"]) for table_id, table in _tables().items()}

    assert "never sum across levels" in warnings["recorded_crimes_by_soum"]
    assert "region is not unique" in warnings["recorded_crimes_by_soum"]
    assert "the Total is '1' here" in warnings["recorded_crimes_by_soum"]
    assert "never sum over all groups" in warnings["crime_victims_annual"]
    assert "Filter on crime_code = '0'" in warnings["crime_victims_annual"]
    assert "never sum months" in warnings["crime_circumstances_monthly"]
    assert "never sum over circumstance_code" in warnings["crime_circumstances_monthly"]
