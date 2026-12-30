from __future__ import annotations

import re
from pathlib import Path

import duckdb
import pytest

from odd.registry import load_registry


CONTENT_API = "https://www.gov.uk/api/content/government/statistical-data-sets/immigration-system-statistics-data-tables"
MEDIA_BASE = "https://assets.publishing.service.gov.uk/media/"
NAMESPACE = "odd.homeoffice_returns.latest"
RELEASE = "6afd7f5160771543f4a44e5f/returns-datasets-sep-2026"
# Table id -> data sheet and the publisher's header for the count.
SHEETS = {
    "returns_by_nationality": ("Data_Ret_D01", "Number of returns"),
    "returns_by_destination": ("Data_Ret_D02", "Number of returns"),
    "offender_returns_by_nationality": ("Data_Ret_D03", "Number of foreign national offender returns"),
    "offender_returns_by_destination": ("Data_Ret_D04", "Number of foreign national offender returns"),
    "asylum_related_returns": ("Data_Ret_D05", "Number of asylum-related returns"),
}


def _source() -> dict:
    registry = load_registry(Path("registry/sources.yml"))
    return next(source for source in registry["sources"] if source["id"] == "homeoffice.returns")


def _tables() -> dict[str, dict]:
    return {table["id"]: table for table in _source()["tables"]}


def _paths() -> dict[str, str]:
    discover_sql = _source()["discovery"]["discover_sql"].replace("{release}", RELEASE)
    rows = duckdb.connect().execute(discover_sql).fetchall()
    assert {reader for _, reader, _ in rows} == {"sql"}
    return {name: path for name, _, path in rows}


def _facade_over(table_id: str, rows: list[dict[str, str]]) -> duckdb.DuckDBPyRelation:
    """Run the facade SQL over fixture rows keyed by the publisher's headers."""
    sql, replaced = re.subn(r"read_xlsx\([^)]*\)", "fixture", _paths()[table_id])
    assert replaced == 1
    con = duckdb.connect()
    headers = re.findall(r'"([^"]+)"', sql.split("FROM fixture")[0])
    columns = ", ".join(f'"{header}" VARCHAR' for header in headers)
    con.execute(f"CREATE TABLE fixture ({columns})")
    for row in rows:
        con.execute(f"INSERT INTO fixture VALUES ({', '.join('?' for _ in headers)})", [row.get(h) for h in headers])
    return con.sql(sql)


def test_source_is_ogl_with_one_table_per_data_sheet() -> None:
    source = _source()
    assert source["license_url"] == "https://www.nationalarchives.gov.uk/doc/open-government-licence/version/3/"
    for part in ("Home Office", "Crown copyright", "Open Government Licence v3.0", "Changes:"):
        assert part in source["attribution"]
    assert source["requirements"]["duckdb_extensions"] == ["httpfs", "excel"]
    assert source["discovery"]["namespace"] == NAMESPACE
    assert source["discovery"]["force_download"] is True

    assert list(_tables()) == list(SHEETS)
    paths = _paths()
    for table_id, (sheet, _) in SHEETS.items():
        assert _tables()[table_id]["ref"] == f"{NAMESPACE}.{table_id}"
        assert f"read_xlsx('{MEDIA_BASE}{RELEASE}.xlsx', sheet = '{sheet}', range = 'A2:" in paths[table_id]


def test_latest_is_the_newest_quarter_not_the_largest_media_id() -> None:
    content = " ".join(
        MEDIA_BASE + path
        for path in (
            "ffffffffffffffffffffffff/returns-datasets-dec-2025.xlsx",
            f"{RELEASE}.xlsx",
            "eeeeeeeeeeeeeeeeeeeeeeee/returns-datasets-jun-2026.xlsx",
            "ffffffffffffffffffffffff/returns-summary-dec-2026-tables.ods",
        )
    )
    resolve_sql = _source()["release"]["latest"]["resolve_sql"]
    offline_sql = resolve_sql.replace(f"read_text('{CONTENT_API}')", "(SELECT $content AS content)")
    assert offline_sql != resolve_sql
    assert duckdb.connect().execute(offline_sql, {"content": content}).fetchall() == [(RELEASE,)]


@pytest.mark.parametrize("table_id", SHEETS)
def test_facade_types_columns_and_drops_empty_sheet_rows(table_id: str) -> None:
    result = _facade_over(table_id, [{"Year": "2025", "Quarter": "2025 Q3", SHEETS[table_id][1]: "1234"}, {}])

    assert result.columns == list(_tables()[table_id]["columns_hint"])
    for column, column_type in zip(result.columns, map(str, result.types)):
        assert column_type == {"year": "INTEGER", "returns": "BIGINT"}.get(column, "VARCHAR")
    [row] = result.fetchall()
    assert (row[0], row[1], row[-1]) == (2025, "2025 Q3", 1234)


def test_labels_that_differ_only_by_case_get_one_spelling() -> None:
    rows = [
        {"Year": "2018", "Return type": f"Non-detained {word} removals", "Return destination group": f"Home {country}"}
        for word, country in (("Enforced", "Country"), ("enforced", "country"))
    ]
    result = _facade_over("returns_by_nationality", rows)
    labels = set(result.select("return_type, return_destination_group").fetchall())
    assert labels == {("Non-detained enforced removals", "Home country")}


def test_a_text_marker_in_a_count_fails_instead_of_becoming_null() -> None:
    with pytest.raises(duckdb.ConversionException):
        _facade_over("returns_by_nationality", [{"Year": "2025", "Number of returns": "z"}]).fetchall()


def test_warnings_cover_the_easy_misreadings() -> None:
    warnings = {table_id: "\n".join(table["warnings"]) for table_id, table in _tables().items()}
    for table_id in ("returns_by_nationality", "returns_by_destination"):
        assert "Both count the same returns" in warnings[table_id]
        assert "Do not compare enforced and voluntary returns before 2010" in warnings[table_id]
        assert "across October 2020" in warnings[table_id]
    for table_id in ("offender_returns_by_nationality", "offender_returns_by_destination", "asylum_related_returns"):
        assert "Do not add them to those tables" in warnings[table_id]
    assert "'Not available'" in warnings["returns_by_destination"]
    for table_id in SHEETS:
        assert "latest 7 quarters are provisional" in warnings[table_id]
        assert f"SET VARIABLE homeoffice_returns_release = '{RELEASE}'" in warnings[table_id]
