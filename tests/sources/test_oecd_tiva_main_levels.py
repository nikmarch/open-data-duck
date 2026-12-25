from __future__ import annotations

import json
import re
from pathlib import Path

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "oecd.tiva.main-levels"
NAMESPACE = "odd.oecd_tiva.x2026"
TABLE_REF = f"{NAMESPACE}.tiva_main_levels"
MEASURES = ["EXGR", "IMGR", "BALGR", "EXGR_DVA", "EXGR_FVA", "FFD_DVA", "DFD_FVA", "BALVAFD"]
URL = (
    "https://sdmx.oecd.org/sti-public/rest/data/OECD.STI.PIE,DSD_TIVA_MAINLV@DF_MAINLV,1.2/"
    f"{'+'.join(MEASURES)}.._T.W.USD.A?startPeriod=1995&endPeriod=2024&format=csvfile"
)
COLUMNS = {
    "DATAFLOW": "VARCHAR",
    "MEASURE": "VARCHAR",
    "REF_AREA": "VARCHAR",
    "ACTIVITY": "VARCHAR",
    "COUNTERPART_AREA": "VARCHAR",
    "UNIT_MEASURE": "VARCHAR",
    "FREQ": "VARCHAR",
    "TIME_PERIOD": "INTEGER",
    "OBS_VALUE": "DOUBLE",
    "UNIT_MULT": "INTEGER",
}
BLOCKED_SQL_TOKENS = {
    "alter", "attach", "call", "checkpoint", "copy", "create", "delete", "detach", "drop",
    "export", "import", "insert", "install", "load", "pragma", "reset", "set", "update", "vacuum",
}


def _load_source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def test_tiva_declares_pinned_bounded_facade() -> None:
    source = _load_source()

    assert source["status"] == "candidate"
    assert source["categories"] == ["trade"]
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["license_url"] == "https://www.oecd.org/en/about/terms-conditions.html"
    assert source["attribution"].startswith("OECD (2026), Trade in Value Added (TiVA) 2026 edition")
    assert source["release"]["latest"]["url"] == URL
    assert source["discovery"]["namespace"] == NAMESPACE
    assert [table["ref"] for table in source["tables"]] == [TABLE_REF]


def test_tiva_discovery_row_matches_direct_control() -> None:
    source = _load_source()
    discover_sql = source["discovery"]["discover_sql"]
    validation = source["tables"][0]["validations"][0]

    assert "'read_csv' AS reader" in discover_sql
    assert f"'{URL}' AS path" in discover_sql
    match = re.search(r"'(\{.*\})' AS reader_options", discover_sql)
    assert match is not None
    assert json.loads(match.group(1)) == {"header": True, "columns": COLUMNS}

    assert f"read_csv('{URL}'" in validation["direct_sql"]
    for column, column_type in COLUMNS.items():
        assert f"'{column}': '{column_type}'" in validation["direct_sql"]
    assert f"FROM {TABLE_REF}" in validation["odd_sql"]
    assert validation["compare"] == "exact"

    def _filter(sql: str) -> str:
        return sql[sql.index("WHERE") :]

    assert _filter(validation["direct_sql"]) == _filter(validation["odd_sql"])


def test_tiva_discover_sql_avoids_blocked_tokens() -> None:
    discover_sql = _load_source()["discovery"]["discover_sql"]
    assert discover_sql.count(";") == 1
    assert not set(re.findall(r"[a-z0-9]+", discover_sql.lower())) & BLOCKED_SQL_TOKENS


def test_tiva_columns_hint_covers_columns_and_measures() -> None:
    columns_hint = _load_source()["tables"][0]["columns_hint"]
    assert list(columns_hint) == list(COLUMNS)
    for measure in MEASURES:
        assert re.search(rf"\b{measure}\b", columns_hint["MEASURE"])


def test_every_tiva_table_carries_the_licence_conditions() -> None:
    """The licence was accepted on condition that each table has both warnings."""
    for table in _load_source()["tables"]:
        warnings = "\n".join(table["warnings"])
        assert "third-party restrictions" in warnings
        assert "60 downloads per hour" in warnings
