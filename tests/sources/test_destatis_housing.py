from __future__ import annotations

import json
import re
from pathlib import Path

import duckdb
import pytest

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "destatis.housing"
NAMESPACE = "odd.destatis_housing.latest"
API_BASE = "https://genesis.destatis.de/genesis/api/rest"
URLS = {
    "house_price_index": f"{API_BASE}/tables/61262-0002/data",
    "building_permits": f"{API_BASE}/tables/31111-0001/data",
    "building_types": f"{API_BASE}/variables/BAUGB1/values",
}


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _paths() -> dict[str, str]:
    rows = duckdb.connect().execute(_source()["discovery"]["discover_sql"]).fetchall()
    assert all(reader == "sql" for _, reader, _ in rows)
    return {name: path for name, _, path in rows}


def _cube(dims: dict[str, list[str]], values: list[float], status: list[str]) -> dict:
    # Reverse the key order: GENESIS does not list category.index in position order.
    dimension = {
        dim: {"category": {"index": {code: codes.index(code) for code in reversed(codes)}}}
        for dim, codes in dims.items()
    }
    return {
        "data": [
            {
                "code": "DS_001",
                "id": list(dims),
                "size": [len(codes) for codes in dims.values()],
                "value": values,
                "status": status,
                "dimension": dimension,
            }
        ]
    }


def _read(tmp_path: Path, table_id: str, payload: dict) -> list[dict]:
    fixture = tmp_path / f"{table_id}.json"
    fixture.write_text(json.dumps(payload))
    sql = _paths()[table_id].replace(URLS[table_id], str(fixture))
    cursor = duckdb.connect().execute(sql)
    columns = [column[0] for column in cursor.description]
    return [dict(zip(columns, row)) for row in cursor.fetchall()]


HPI_DIMS = {
    "statistic": ["61262"],
    "DINSG": ["DG"],
    "content": ["PRE026$QMU", "PRE038$QMU", "PRE037$QMU"],
    "QUARTG": ["QUART1", "QUART2"],
    "JAHR": ["2025", "2026"],
}
PERMIT_DIMS = {
    "BAUBR1": ["BAUART1"],
    "statistic": ["31111"],
    "DINSG": ["DG"],
    "BAUTK1": ["BTK-GEB", "BTK-GEB-NEU"],
    "content": ["FLC003$QMU", "WOHN01$QMU"],
    "JAHR": ["2024", "2025"],
    "BAUGB1": ["GBD-W", "GBD-NW"],
}


def test_destatis_housing_source_contract() -> None:
    source = _source()
    assert source["status"] == "candidate"
    assert source["categories"] == ["property-housing"]
    assert source["license_url"] == "https://www.govdata.de/dl-de/by-2-0"
    assert "61262-0002 / 31111-0001" in source["attribution"]
    assert "auth" not in source
    assert source["discovery"]["namespace"] == NAMESPACE
    assert [table["id"] for table in source["tables"]] == list(URLS)
    for table in source["tables"]:
        (validation,) = table["validations"]
        assert table["ref"] == validation["id"] == f"{NAMESPACE}.{table['id']}"
        assert URLS[table["id"]] in validation["direct_sql"]
        assert "list_sort" not in validation["direct_sql"]
        assert f"FROM {table['ref']}" in validation["odd_sql"]


def test_destatis_housing_discovery_uses_only_keyless_urls() -> None:
    paths = _paths()
    assert list(paths) == list(URLS)
    for table_id, path in paths.items():
        assert re.findall(r"https://[^']+", path) == [URLS[table_id]]
        assert ";" not in path


def test_house_price_index_decodes_cells_and_drops_unpublished_quarters(tmp_path: Path) -> None:
    values = [float(n) for n in range(1, 13)]
    status = ["e", "p", "e", "..."] * 3
    rows = _read(tmp_path, "house_price_index", _cube(HPI_DIMS, values, status))

    columns = next(table for table in _source()["tables"] if table["id"] == "house_price_index")["columns_hint"]
    assert list(rows[0]) == list(columns)
    got = {(r["measure_code"], r["jahr"], r["quarter"]): (r["index_2025_100"], r["status"]) for r in rows}
    assert len(rows) == len(got) == 9
    assert got["PRE026", 2026, 1] == (2.0, "p")
    assert got["PRE038", 2025, 2] == (7.0, "e")
    assert got["PRE037", 2025, 1] == (9.0, "e")
    assert ("PRE026", 2026, 2) not in got
    assert {str(r["period"]) for r in rows} == {"2025-01-01", "2025-04-01", "2026-01-01"}


def test_building_permits_decodes_cells_and_nulls_unpublished_zeros(tmp_path: Path) -> None:
    values = [float(n) for n in range(16)]
    status = ["e"] * 16
    values[0], status[0] = 0.0, "-"
    values[1], status[1] = 0.0, "x"
    values[4] = 0.0
    values[5] = -3.0
    rows = _read(tmp_path, "building_permits", _cube(PERMIT_DIMS, values, status))

    columns = next(table for table in _source()["tables"] if table["id"] == "building_permits")["columns_hint"]
    assert list(rows[0]) == list(columns)
    got = {
        (r["construction_work_code"], r["measure_code"], r["jahr"], r["building_type_code"]): r for r in rows
    }
    assert len(rows) == len(got) == 16
    assert got["BTK-GEB", "FLC003", 2024, "GBD-W"]["value"] is None
    assert got["BTK-GEB", "FLC003", 2024, "GBD-NW"]["value"] is None
    # A published zero and a negative net change are real values.
    assert got["BTK-GEB", "WOHN01", 2024, "GBD-W"]["value"] == 0.0
    assert got["BTK-GEB", "WOHN01", 2024, "GBD-NW"]["value"] == -3.0
    assert got["BTK-GEB-NEU", "FLC003", 2025, "GBD-W"]["value"] == 10.0
    assert got["BTK-GEB-NEU", "FLC003", 2025, "GBD-W"]["unit"] == "1000 m3"
    assert got["BTK-GEB-NEU", "WOHN01", 2025, "GBD-NW"]["value"] == 15.0
    assert got["BTK-GEB-NEU", "WOHN01", 2025, "GBD-NW"]["measure"] == "Dwellings"


@pytest.mark.parametrize(
    ("table_id", "dims"), [("house_price_index", HPI_DIMS), ("building_permits", PERMIT_DIMS)]
)
def test_cubes_fail_loudly_when_the_layout_changes(tmp_path: Path, table_id: str, dims: dict) -> None:
    reordered = dict(reversed(dims.items()))
    size = 1
    for codes in dims.values():
        size *= len(codes)
    with pytest.raises(duckdb.Error, match="unexpected JSON-stat dimension order"):
        _read(tmp_path, table_id, _cube(reordered, [1.0] * size, ["e"] * size))
