from __future__ import annotations

import json
import re
from pathlib import Path

import duckdb

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "nec_kr.elections"
NAMESPACE = "odd.nec_kr.latest"
DOWNLOAD = "https://www.data.go.kr/cmm/cmm/fileDownload.do?fileDetailSn=1&atchFileId="
TABLES = {
    "president_2025_votes": ("FILE_000000003525373", None, ["시도명", "구시군명", "읍면동명", "투표구명", "후보자", "득표수"]),
    "assembly_2024_constituency_votes": (
        "FILE_000000003172714",
        "cp949",
        ["시도명", "선거구명", "법정읍면동명", "투표구명", "후보자", "득표수"],
    ),
    "assembly_2024_list_votes": ("FILE_000000003182982", "cp949", ["시도명", "구시군명", "읍면동명", "투표구명", "정당", "득표수"]),
}
BLOCKED_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
    "getvariable", "current_setting", "duckdb_settings", "duckdb_secrets",
}


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _tables() -> dict[str, dict]:
    return {table["id"]: table for table in _source()["tables"]}


def _discovery_rows() -> dict[str, tuple]:
    discover_sql = _source()["discovery"]["discover_sql"]
    rows = duckdb.connect().execute(discover_sql.rstrip().rstrip(";")).fetchall()
    return {row[0]: row for row in rows}


def test_nec_kr_is_an_open_license_csv_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["license_url"] == "https://www.kogl.or.kr/info/licenseType1.do"
    assert "중앙선거관리위원회" in source["attribution"] and "KOGL Type 1" in source["attribution"]
    assert source["requirements"] == {"duckdb_extensions": ["httpfs", "encodings"]}
    assert source["discovery"]["namespace"] == NAMESPACE
    assert list(_tables()) == list(TABLES)
    assert source["release"]["latest"]["source_release"] == "2025-06-03"


def test_nec_kr_discovery_sql_is_safe_and_pins_each_csv() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]
    # Native ValidateSourceControlledSql rejects semicolons and blocked tokens.
    assert discover_sql.count(";") == 1
    assert not set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower())) & BLOCKED_TOKENS

    rows = _discovery_rows()
    assert set(rows) == set(TABLES)
    for table_id, (file_id, encoding, columns) in TABLES.items():
        name, reader, path, layer, options = rows[table_id]
        assert reader == "read_csv" and layer is None
        assert path == DOWNLOAD + file_id
        parsed = json.loads(options)
        assert parsed.get("encoding") == encoding
        assert list(parsed["columns"]) == columns
        assert parsed["columns"]["득표수"] == "BIGINT"
        assert all(kind == "VARCHAR" for column, kind in parsed["columns"].items() if column != "득표수")


def test_nec_kr_tables_have_hints_and_matching_validation_pairs() -> None:
    for table_id, table in _tables().items():
        file_id, encoding, columns = TABLES[table_id]
        assert table["ref"] == f"{NAMESPACE}.{table_id}"
        assert list(table["columns_hint"]) == columns
        assert any("Never sum 득표수" in warning for warning in table["warnings"])
        (validation,) = table["validations"]
        assert validation["id"] == table["ref"]
        assert f"FROM {validation['id']}" in validation["odd_sql"]
        assert f"atchFileId={file_id}&" in validation["direct_sql"]
        assert ("encoding = 'cp949'" in validation["direct_sql"]) == (encoding == "cp949")
        assert validation["direct_sql"].split("\nWHERE ")[-1] == validation["odd_sql"].split("\nWHERE ")[-1]
