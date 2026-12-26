from __future__ import annotations

import json
import re
from pathlib import Path

import duckdb

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "rada.open-data.mps"
NAMESPACE = "odd.rada.latest"
CSV_URLS = {
    "skl9": "https://data.rada.gov.ua/ogd/mps/skl9/mps09-data.csv",
    "skl8": "https://data.rada.gov.ua/ogd/mps/skl8/mps08-data.csv",
}
COMMON_HEAD = [
    "id", "rada_id", "nreg", "convocation", "full_name", "first_name", "second_name", "last_name",
    "short_name", "other_name", "date_begin", "date_end", "district_text", "district_name", "district_num",
    "region_id", "region_name", "party_text", "party_id", "party_name", "num_in_party", "anketa_data",
    "anketa_url", "photo", "photo_id", "gender", "birthday", "education",
]
SKL9_COLUMNS = COMMON_HEAD + [
    "college", "academic", "old_profession", "old_post", "old_member", "new_member", "resignation_text",
]
SKL8_COLUMNS = COMMON_HEAD + ["old_member", "new_member", "address", "resignation_text"]
BIGINT_COLUMNS = {"id", "convocation", "district_num", "region_id", "party_id", "num_in_party", "gender"}
DATE_COLUMNS = {"date_begin", "date_end", "birthday"}
BLOCKED_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
    "getvariable", "current_setting", "duckdb_settings", "duckdb_secrets",
}


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _table() -> dict:
    [table] = _source()["tables"]
    return table


def _discovery_rows(release: str) -> list[tuple]:
    discover_sql = _source()["discovery"]["discover_sql"].replace("{release}", release)
    return duckdb.connect().execute(discover_sql.rstrip().rstrip(";")).fetchall()


def _columns(release: str) -> dict[str, str]:
    [row] = _discovery_rows(release)
    return json.loads(row[4])["columns"]


def _select_list(sql: str) -> str:
    start = sql.index("\nSELECT ")
    return sql[start : sql.index("\nFROM ", start)]


def _after_from(sql: str) -> str:
    match = re.search(r"\nWHERE ", sql)
    assert match is not None
    return sql[match.start() :]


def test_rada_mps_is_a_cc_by_csv_source_with_convocation_releases() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["categories"] == ["elections"]
    assert source["geography"] == [{"level": "country", "code": "UA"}]
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["license_url"] == "https://data.rada.gov.ua/open/main/terms"
    assert "CC BY 4.0" in source["attribution"]
    assert "data.rada.gov.ua" in source["attribution"]
    assert "Verkhovna Rada" in source["authority"]
    assert source["discovery"]["namespace"] == NAMESPACE
    assert [table["id"] for table in source["tables"]] == ["mps"]
    for legacy_field in ("duckdb", "description", "homepage", "ai", "tags", "topics"):
        assert legacy_field not in source

    release = source["release"]
    assert release["latest"]["resolve_sql"].strip() == "SELECT 'skl9' AS release;"
    assert release["latest"]["url"] == "https://data.rada.gov.ua/open/data/mps-skl9"
    assert release["pinned"] == {"duckdb_setting": "rada_convocation", "example": "skl8"}


def test_rada_mps_discovery_sql_is_safe_and_pins_a_schema_per_convocation() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]
    # Native ValidateSourceControlledSql rejects any semicolon and blocked tokens.
    assert discover_sql.count(";") == 1
    assert not set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower())) & BLOCKED_TOKENS

    for release, url in CSV_URLS.items():
        [(name, reader, path, layer, reader_options)] = _discovery_rows(release)
        assert (name, reader, path, layer) == ("mps", "read_csv", url, None)
        options = json.loads(reader_options)
        assert options["header"] is True
        columns = options["columns"]
        expected = SKL9_COLUMNS if release == "skl9" else SKL8_COLUMNS
        assert list(columns) == expected
        for column, column_type in columns.items():
            if column in BIGINT_COLUMNS:
                assert column_type == "BIGINT", column
            elif column in DATE_COLUMNS:
                assert column_type == "DATE", column
            else:
                assert column_type == "VARCHAR", column

    assert len(SKL9_COLUMNS) == 35 and len(SKL8_COLUMNS) == 32
    # An unknown convocation id yields a NULL path so the facade reports "no table" instead of a 404.
    [(_, _, path, _, reader_options)] = _discovery_rows("skl7")
    assert path is None and reader_options is None


def test_rada_mps_validation_pair_reads_the_skl9_csv_with_the_facade_schema() -> None:
    table = _table()
    [validation] = table["validations"]
    columns = _columns("skl9")

    assert table["ref"] == f"{NAMESPACE}.mps"
    assert table["rows_basis"] == "full"
    assert validation["id"] == "odd.rada.skl9.mps"
    assert validation["release"] == "skl9"
    # mps09-data.csv is regenerated in place; there is no upstream version id to pin.
    assert validation["source_release_floats"] is True
    assert "source_release" not in validation
    assert validation["compare"] == "exact"
    assert validation["order_by"] == ["id"]
    assert validation["limit"] == 5
    direct_sql, odd_sql = validation["direct_sql"], validation["odd_sql"]
    assert f"'{CSV_URLS['skl9']}'" in direct_sql
    assert "header = true" in direct_sql
    for column, column_type in columns.items():
        assert f"'{column}': '{column_type}'" in direct_sql
    assert "FROM odd.rada.skl9.mps\n" in odd_sql
    assert "read_csv" not in odd_sql
    assert "WHERE region_name = 'Львівська область'" in odd_sql
    assert _select_list(direct_sql) == _select_list(odd_sql)
    assert _after_from(direct_sql) == _after_from(odd_sql)


def test_rada_mps_hints_and_warnings_cover_party_fields_duplicates_and_releases() -> None:
    table = _table()
    # Hints describe the union of both convocations' columns (skl8-only address included).
    assert list(table["columns_hint"]) == SKL9_COLUMNS
    for skl8_only in ("address",):
        assert skl8_only in "\n".join(table["warnings"])
    assert "Not present in release skl8" in table["columns_hint"]["college"]
    assert "1 = male, 2 = female" in table["columns_hint"]["gender"]
    assert "NULL while the mandate is current" in table["columns_hint"]["date_end"]

    warnings = "\n".join(table["warnings"])
    folded = warnings.casefold()
    assert "party_text" in warnings and "party_name" in warnings
    assert "faction" in folded
    assert "count(DISTINCT id)" in warnings
    assert "date_end IS NULL" in warnings
    assert "district_num IS NULL" in warnings
    assert "SET VARIABLE rada_convocation = 'skl8'" in warnings
    assert "odd.rada.skl8.mps" in warnings
    assert "regenerated in place" in folded
    assert "cyrillic" in folded
    assert "personal data" in folded
    assert "ogd/zal" in warnings
    assert "smoke sample" in folded and "8815" in warnings
    assert "overlap" in folded and "customs_ua" in warnings

    ask_for = "\n".join(table["ask_for"])
    assert "skl8" in ask_for
    assert "date_end IS NULL" in ask_for
    assert "region_name" in ask_for and "district_num" in ask_for
    assert "party_text" in ask_for and "party_name" in ask_for
