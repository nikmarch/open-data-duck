from __future__ import annotations

import os
from pathlib import Path

import duckdb
import pytest

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "eia.opendata.bulk"
BULK_URL = "https://www.eia.gov/opendata/bulk"
NAMESPACE = "odd.eia_bulk.latest"
TABLE_DATASETS = {
    "natural_gas_series": "NG",
    "petroleum_series": "PET",
    "seds_series": "SEDS",
}


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def test_eia_opendata_bulk_declares_three_zipfs_read_json_facades() -> None:
    source = _source()
    tables = {table["id"]: table for table in source["tables"]}

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["license_url"] == "https://www.eia.gov/about/copyrights_reuse.php"
    assert source["requirements"] == {"duckdb_extensions": ["httpfs", {"name": "zipfs", "repository": "community"}]}
    assert source["release"]["latest"]["url"] == f"{BULK_URL}/manifest.txt"
    assert "resolve_sql" not in source["release"]["latest"]
    assert source["discovery"]["namespace"] == NAMESPACE
    assert list(tables) == list(TABLE_DATASETS)

    for table_id, dataset in TABLE_DATASETS.items():
        table = tables[table_id]
        ref = f"{NAMESPACE}.{table_id}"
        validation = table["validations"][0]
        assert table["ref"] == ref
        assert validation["id"] == ref
        assert validation["release"] == "latest"
        assert validation["compare"] == "exact"
        assert validation["order_by"] == ["series_id"]
        assert validation["limit"] == 5

        direct = validation["direct_sql"]
        assert "INSTALL zipfs FROM community;" in direct
        assert f"read_json('zip://{BULK_URL}/{dataset}.zip/{dataset}.txt'" in direct
        assert "format = 'newline_delimited'" in direct
        assert "columns = {" in direct
        assert "series_id IS NOT NULL" in direct
        assert "copyright = 'None'" in direct

        odd_sql = validation["odd_sql"]
        assert f"FROM {ref}" in odd_sql
        assert "copyright = 'None'" in odd_sql
        assert "zip://" not in odd_sql

        for column in ["series_id", "name", "units", "f", "copyright", "start", "end", "last_updated", "data"]:
            assert column in table["columns_hint"], (table_id, column)

        warnings = "\n".join(table["warnings"]).casefold()
        for fragment in ["rewrites the bulk zip", "pins read_json columns", "unnest(data)", "apiv1"]:
            assert fragment in warnings, (table_id, fragment)

    # EIA-930 hourly grid data (EBA.zip) is covered by eia.eia930.balance.
    assert "EBA.zip" not in source["discovery"]["discover_sql"]
    third_party = "\n".join(
        "\n".join(tables[table_id]["warnings"]) for table_id in ["natural_gas_series", "petroleum_series"]
    )
    assert third_party.count("Thomson-Reuters") == 2


def test_eia_opendata_bulk_discovery_is_single_statement_sql_reader() -> None:
    """Category-tree rows carry different keys, so each table is a
    source-controlled `reader: sql` SELECT over read_json with pinned columns
    that also drops those rows."""
    source = _source()
    connection = duckdb.connect()
    rows = connection.execute(source["discovery"]["discover_sql"]).fetchall()

    assert [(name, reader) for name, reader, _path in rows] == [(name, "sql") for name in TABLE_DATASETS]
    for name, _reader, path in rows:
        dataset = TABLE_DATASETS[name]
        assert ";" not in path
        assert path.lstrip().upper().startswith("SELECT ")
        assert f"read_json('zip://{BULK_URL}/{dataset}.zip/{dataset}.txt'" in path
        assert "format = 'newline_delimited'" in path
        assert "data: 'JSON[]'" in path
        assert path.rstrip().endswith("WHERE series_id IS NOT NULL")
        # The pinned column set must cover every documented column.
        table = next(table for table in source["tables"] if table["id"] == name)
        for column in table["columns_hint"]:
            pinned = f'"{column}": ' if column == "end" else f"{column}: "
            assert pinned in path, (name, column)


@pytest.mark.skipif(
    os.environ.get("ODD_DUCKDB_NETWORK_TESTS") != "1",
    reason="set ODD_DUCKDB_NETWORK_TESTS=1 to read the live EIA bulk ZIPs through community zipfs",
)
def test_eia_opendata_bulk_live_natural_gas_facade_sql_returns_series() -> None:
    """Network smoke on the smallest archive (NG, about 4.6 MB): the exact
    facade SQL returns series rows only, with a parseable observations array."""
    source = _source()
    connection = duckdb.connect()
    connection.execute("INSTALL httpfs; LOAD httpfs; INSTALL zipfs FROM community; LOAD zipfs;")
    rows = connection.execute(source["discovery"]["discover_sql"]).fetchall()
    natural_gas_sql = next(path for name, _reader, path in rows if name == "natural_gas_series")

    total, without_id, public_domain = connection.execute(
        f"""
        SELECT count(*), count(*) FILTER (WHERE series_id IS NULL), count(*) FILTER (WHERE copyright = 'None')
        FROM ({natural_gas_sql})
        """
    ).fetchone()
    assert total > 10_000
    assert without_id == 0
    assert public_domain > total - 100

    period, value = connection.execute(
        f"""
        SELECT d->>0, TRY_CAST(d->>1 AS DOUBLE)
        FROM (SELECT unnest(data) AS d FROM ({natural_gas_sql}) WHERE series_id = 'NG.N9070US2.M')
        LIMIT 1
        """
    ).fetchone()
    assert len(period) == 6 and period.isdigit()
    assert value > 0
