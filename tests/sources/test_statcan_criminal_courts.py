from __future__ import annotations

import json
import re
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import duckdb
import pytest

from odd.registry import load_registry


SOURCE_ID = "statcan.criminal-courts"
NAMESPACE = "odd.statcan_criminal_courts.latest"
PRODUCT_IDS = {
    "custody_length": "35100033",
    "adult_decisions": "35100027",
    "adult_sentences": "35100030",
    "youth_decisions": "35100038",
}
# Member ids per dimension in the publisher's table order. Age and sex stay on 1, the total.
SELECTED_MEMBER_COUNTS = {
    "adult_decisions": [17, 42, 1, 1, 2, 6],
    "adult_sentences": [17, 42, 1, 1, 1, 7],
    "youth_decisions": [15, 42, 1, 1, 2, 7],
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


def _paths() -> dict[str, str]:
    rows = duckdb.connect().execute(_source()["discovery"]["discover_sql"]).fetchall()
    assert {reader for _, reader, _ in rows} == {"sql"}
    return {name: path for name, _, path in rows}


def _url(sql: str) -> str:
    [url] = re.findall(r"read_csv\('([^']+)'", sql)
    return url


def _facade_over(table_id: str, row: dict[str, str]) -> duckdb.DuckDBPyRelation:
    """Run the facade SQL over one fixture row keyed by the publisher's headers."""
    sql, replaced = re.subn(r"read_csv\('[^']+', header = true, all_varchar = true\)", "fixture", _paths()[table_id])
    assert replaced == 1
    headers = re.findall(r'"([^"]+)"', sql)
    con = duckdb.connect()
    con.execute("CREATE TABLE fixture ({})".format(", ".join(f'"{header}" VARCHAR' for header in headers)))
    con.execute(f"INSERT INTO fixture VALUES ({', '.join('?' for _ in headers)})", [row.get(h) for h in headers])
    return con.sql(sql)


def test_source_declares_licence_and_publisher_tables() -> None:
    source = _source()
    assert source["license_url"] == "https://open.canada.ca/en/open-government-licence-canada"
    # The licence asks for this notice; the Changes sentence covers the renames, casts and selection.
    assert source["attribution"].startswith("Source: Statistics Canada, ")
    for part in ("Open Government Licence – Canada", "Changes:"):
        assert part in source["attribution"]
    assert source["requirements"]["duckdb_extensions"] == ["httpfs", {"name": "zipfs", "repository": "community"}]
    assert source["discovery"]["namespace"] == NAMESPACE
    assert list(_tables()) == list(PRODUCT_IDS) == list(_paths())
    for table_id, pid in PRODUCT_IDS.items():
        assert _tables()[table_id]["ref"] == f"{NAMESPACE}.{table_id}"
        assert f"Table 35-10-{pid[4:]}-01" in source["attribution"]


def test_discovery_sql_has_no_token_the_native_policy_rejects() -> None:
    tokens = set(re.findall(r"[A-Za-z0-9_]+", _source()["discovery"]["discover_sql"].lower()))
    assert not tokens & BLOCKED_TOKENS


def test_custody_length_reads_the_full_table_zip() -> None:
    assert _url(_paths()["custody_length"]) == (
        "zip://https://www150.statcan.gc.ca/n1/tbl/csv/35100033-eng.zip/35100033.csv"
    )


@pytest.mark.parametrize("table_id", SELECTED_MEMBER_COUNTS)
def test_large_tables_read_all_members_but_only_age_and_sex_totals(table_id: str) -> None:
    url = urlsplit(_url(_paths()[table_id]))
    assert url.netloc == "www150.statcan.gc.ca"
    query = {key: values[0] for key, values in parse_qs(url.query).items()}
    assert query["pid"] == PRODUCT_IDS[table_id] + "01"
    assert query["csvLocale"] == "en"
    # An open date range, so a new fiscal year appears without a registry change.
    assert (query["startDate"], query["endDate"]) == ("19900101", "20991231")
    members = json.loads(query["selectedMembers"])
    assert members == [list(range(1, count + 1)) for count in SELECTED_MEMBER_COUNTS[table_id]]


@pytest.mark.parametrize("table_id", PRODUCT_IDS)
def test_facade_columns_types_and_missing_values(table_id: str) -> None:
    # The adult tables publish some offence labels with a trailing space.
    result = _facade_over(table_id, {"REF_DATE": "2024/2025", "Offences": "Motor vehicle theft ", "VALUE": "139"})
    assert result.columns == list(_tables()[table_id]["columns_hint"])
    for column, column_type in zip(result.columns, map(str, result.types)):
        assert column_type == ("DOUBLE" if column == "value" else "VARCHAR")
    assert result.project("fiscal_year, offence, value").fetchall() == [("2024/2025", "Motor vehicle theft", 139.0)]

    missing = _facade_over(table_id, {"REF_DATE": "2024/2025", "GEO": "Quebec", "STATUS": ".."})
    assert missing.project("value, status").fetchall() == [(None, "..")]


@pytest.mark.parametrize("table_id", PRODUCT_IDS)
def test_a_text_marker_in_the_value_fails_instead_of_becoming_null(table_id: str) -> None:
    with pytest.raises(duckdb.ConversionException):
        _facade_over(table_id, {"REF_DATE": "2024/2025", "VALUE": "x"}).fetchall()


@pytest.mark.parametrize("table_id", PRODUCT_IDS)
def test_validation_pair_runs_the_same_query_on_the_same_file(table_id: str) -> None:
    [validation] = _tables()[table_id]["validations"]
    assert validation["id"] == f"{NAMESPACE}.{table_id}"
    direct_sql, odd_sql = validation["direct_sql"], validation["odd_sql"]
    assert _url(direct_sql) == _url(_paths()[table_id])
    assert direct_sql.split("\n)\n", 1)[1] == odd_sql.split(f"FROM {NAMESPACE}.{table_id}\n", 1)[1]
    assert f"LIMIT {validation['limit']};" in odd_sql


def test_warnings_cover_the_easy_misreadings() -> None:
    warnings = {table_id: "\n".join(table["warnings"]) for table_id, table in _tables().items()}
    for text in warnings.values():
        assert "Quebec has no data from 2021/2022 to 2024/2025" in text
        assert "offence mixes totals, groups and single offences" in text
        assert "not a count of people" in text
    for table_id in SELECTED_MEMBER_COUNTS:
        assert "Totals for age and sex only" in warnings[table_id]
        assert f"{PRODUCT_IDS[table_id]}-eng.zip" in warnings[table_id]
    for table_id in ("adult_decisions", "youth_decisions"):
        assert "Always filter charge_or_case" in warnings[table_id]
        assert "'Percentage guilty' next to the counts" in warnings[table_id]
    assert "Always filter statistic" in warnings["custody_length"]
    assert "Manitoba has no custody lengths" in warnings["custody_length"]
    assert "Do not add sentence types" in warnings["adult_sentences"]
