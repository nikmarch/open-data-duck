from __future__ import annotations

import re
from pathlib import Path

import duckdb

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "elections_canada.turnout-age-gender"
NAMESPACE = "odd.elections_canada_turnout_age_gender.latest"
CSV_URL = (
    "https://open.canada.ca/data/dataset/b545fe25-5cf5-4488-9923-b5c2ebeeb8cc/resource/"
    "73586e35-290d-431c-94ba-5cf8a97c4ae5/download/turnout_by_age_gender_and_province_ge38_ge45.csv"
)
COLUMNS = [
    "year", "election_number", "election", "province_id", "province", "gender",
    "age_group_id", "age_group", "votes", "eligible_electors", "turnout",
]  # fmt: skip
BLOCKED_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
    "getvariable", "current_setting", "duckdb_settings", "duckdb_secrets",
}  # fmt: skip


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _table() -> dict:
    (table,) = _source()["tables"]
    return table


def _discovery_row() -> tuple:
    discover_sql = _source()["discovery"]["discover_sql"]
    (row,) = duckdb.connect().execute(discover_sql.rstrip().rstrip(";")).fetchall()
    return row


def _select_list(sql: str) -> str:
    start = sql.index("\nSELECT ")
    return sql[start : sql.index("\nFROM ", start)]


def _after_from(sql: str) -> str:
    match = re.search(r"\n(WHERE|GROUP BY|ORDER BY) ", sql)
    assert match is not None
    return sql[match.start() :]


def test_turnout_is_an_ogl_canada_csv_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["categories"] == ["elections", "demographics"]
    assert source["geography"] == [{"level": "country", "code": "CA"}]
    assert source["license_url"] == "https://open.canada.ca/en/open-government-licence-canada"
    assert "Open Government Licence – Canada" in source["attribution"]
    assert "Elections Canada" in source["attribution"]
    assert "b545fe25-5cf5-4488-9923-b5c2ebeeb8cc" in source["attribution"]
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["release"]["latest"]["source_release"] == "2026-09-15"
    assert source["discovery"]["namespace"] == NAMESPACE
    assert [table["id"] for table in source["tables"]] == ["turnout"]


def test_turnout_discovery_sql_is_safe_and_parses() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]
    # Native ValidateSourceControlledSql rejects any semicolon and blocked tokens.
    assert discover_sql.count(";") == 1
    assert not set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower())) & BLOCKED_TOKENS

    name, reader, path = _discovery_row()
    assert name == "turnout"
    assert reader == "sql"
    assert ";" not in path
    assert len(duckdb.connect().extract_statements(path)) == 1
    assert f"read_csv('{CSV_URL}'" in path
    # English labels only; the French *_F columns are dropped.
    assert "_F" not in path
    for column in COLUMNS:
        assert f" AS {column}" in path, column
    # Counts and the share are typed so a new text marker fails instead of widening to VARCHAR.
    for typed in ("'VOTES': 'BIGINT'", "'ELIGIBLE_ELECTORS': 'BIGINT'", "'TURNOUT_ELIGIBLE_ELECTOR': 'DOUBLE'"):
        assert typed in path, typed


def test_turnout_reader_sql_works_on_a_sample(tmp_path: Path) -> None:
    _name, _reader, path = _discovery_row()
    sample = (
        "\ufeffYEAR,ELECTION_E,ELECTION_F,PROVINCE_ID,PROVINCE_E,PROVINCE_F,GENDER_E,GENDER_F,"
        "AGE_GROUP_ID,AGE_GROUP_E,AGE_GROUP_F,VOTES,ELIGIBLE_ELECTORS,TURNOUT_ELIGIBLE_ELECTOR\n"
        '2025,"GE 45, 2025","ÉG 45, 2025",99,Canada,Canada,All genders,Tous les genres,'
        "3,18 to 24 years,18 à 24 ans,1525385,2729895,0.558770393\n"
        '2004,"GE 38, 2004","ÉG 38, 2004",62,Nunavut,Nunavut,All genders,Tous les genres,'
        "9,75 years and over,75 ans et plus,85,178,0.47529498258\n"
    )
    sample_path = tmp_path / "turnout_sample.csv"
    sample_path.write_text(sample, encoding="utf-8")
    local_sql = path.replace(CSV_URL, str(sample_path))

    connection = duckdb.connect()
    relation = connection.sql(local_sql)
    assert relation.columns == COLUMNS
    assert relation.types[0] == "BIGINT"
    assert relation.types[1] == "BIGINT"
    assert relation.types[-1] == "DOUBLE"
    rows = relation.order("year").fetchall()
    assert rows == [
        (2004, 38, "GE 38, 2004", 62, "Nunavut", "All genders", 9, "75 years and over", 85, 178, 0.47529498258),
        (2025, 45, "GE 45, 2025", 99, "Canada", "All genders", 3, "18 to 24 years", 1525385, 2729895, 0.558770393),
    ]


def test_turnout_validation_pair_matches() -> None:
    table = _table()
    ref = f"{NAMESPACE}.turnout"
    assert table["ref"] == ref
    assert table["rows_basis"] == "full"
    assert table["rows_estimate"] == 2800
    (validation,) = table["validations"]
    assert validation["id"] == ref
    assert validation["release"] == "latest"
    assert validation["source_release"] == "2026-09-15"
    assert validation["compare"] == "exact"
    assert validation["order_by"] == ["year"]
    assert validation["limit"] == 8
    direct_sql, odd_sql = validation["direct_sql"], validation["odd_sql"]
    assert CSV_URL in direct_sql
    assert f"FROM {ref}\n" in odd_sql
    assert "read_" not in odd_sql
    # Same shape on both sides; the direct side reads the upstream column names.
    assert _select_list(odd_sql) == "\nSELECT year, votes, eligible_electors, round(turnout, 4) AS turnout"
    assert "round(TURNOUT_ELIGIBLE_ELECTOR, 4) AS turnout" in _select_list(direct_sql)
    assert "PROVINCE_E = 'Canada' AND GENDER_E = 'All genders' AND AGE_GROUP_E = '18 to 24 years'" in direct_sql
    assert "province = 'Canada' AND gender = 'All genders' AND age_group = '18 to 24 years'" in odd_sql
    assert _after_from(direct_sql).splitlines()[2:] == _after_from(odd_sql).splitlines()[2:] == ["ORDER BY year", "LIMIT 8;"]


def test_turnout_hints_and_warnings() -> None:
    table = _table()
    assert list(table["columns_hint"]) == COLUMNS
    assert "99 Canada" in table["columns_hint"]["province_id"]
    assert "Men+" in table["columns_hint"]["gender"]
    assert "0 to 1" in table["columns_hint"]["turnout"]

    warnings = "\n".join(table["warnings"])
    assert "province = 'Canada', gender = 'All genders' and age_group = 'All ages'" in warnings
    assert "'First time' and 'Not first time' are the two parts of '18 to 24 years'" in warnings
    assert "not of registered electors" in warnings
    assert "2004 and 2006 have no split by gender" in warnings
    assert "Do not recompute it as votes / eligible_electors" in warnings
    assert "Yukon" in warnings
    assert "elections_canada.ge45" in warnings
