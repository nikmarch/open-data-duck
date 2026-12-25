"""Every ArcGIS facade reads its whole layer through the paged native reader."""

from __future__ import annotations

import re
from pathlib import Path

import duckdb
import pytest

from odd.registry import load_registry

LAYER_CALL = re.compile(r"open_data_arcgis_layer\('(https://[^'?]+/(?:FeatureServer|MapServer)/\d+)'\)")


def _facades() -> list[tuple[str, dict, dict]]:
    registry = load_registry(Path("registry/sources.yml"))
    return [
        (table["ref"], source, table)
        for source in registry["sources"]
        if source["id"].startswith("arcgis.") and source.get("discovery")
        for table in source["tables"]
    ]


FACADES = _facades()


def _path(source: dict, table: dict) -> str:
    rows = duckdb.connect().execute(source["discovery"]["discover_sql"]).fetchall()
    [(reader, path)] = [(reader, path) for name, reader, path in rows if name == table["id"]]
    assert reader == "sql"
    return path


def test_all_arcgis_tables_are_covered() -> None:
    assert len(FACADES) == 16


@pytest.mark.parametrize(("source", "table"), [f[1:] for f in FACADES], ids=[f[0] for f in FACADES])
def test_facade_reads_the_full_layer(source: dict, table: dict) -> None:
    path = _path(source, table)

    assert len(LAYER_CALL.findall(path)) == 1
    assert "read_json" not in path
    assert ";" not in path
    # A sort or limit inside the facade would read every page for LIMIT 5, or hide rows.
    assert not re.search(r"\b(ORDER BY|LIMIT)\b", path, re.IGNORECASE)
    assert table["rows_basis"] == "full"
    assert any(warning.startswith("Reads the whole layer") for warning in table["warnings"])
    assert not re.search(r"\bsample\b", " ".join([table["description"], *table["warnings"]]), re.IGNORECASE)


@pytest.mark.parametrize(("source", "table"), [f[1:] for f in FACADES], ids=[f[0] for f in FACADES])
def test_facade_columns_match_columns_hint(source: dict, table: dict) -> None:
    path = _path(source, table)
    projection = path[: path.index("FROM open_data_arcgis_layer")]
    fields = re.findall(r"(\w+)(?: AS (?:BIGINT|INTEGER|DOUBLE|VARCHAR|DATE)\))?\)? AS \w+,?\s", projection)
    # DuckDB names are case-insensitive, as they are for the reader's own columns.
    stand_in = ", ".join(
        f'NULL::{"TIMESTAMP" if field == "FUT_YEAR" else "VARCHAR"} AS "{field}"' for field in dict.fromkeys(fields)
    )
    local = LAYER_CALL.sub(f"(SELECT {stand_in})", path)

    columns = [row[0] for row in duckdb.connect().execute(f"DESCRIBE {local}").fetchall()]
    assert columns == list(table["columns_hint"])
