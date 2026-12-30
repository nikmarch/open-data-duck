from __future__ import annotations

from pathlib import Path

import duckdb

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "odre.registre.production-storage-installations"
REF = "odd.odre.latest.production_installations"
EXPORT_URL = (
    "https://odre.opendatasoft.com/api/explore/v2.1/catalog/datasets/"
    "registre-national-installation-production-stockage-electricite-agrege/exports/parquet"
)


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _table() -> dict:
    (table,) = _source()["tables"]
    return table


def test_license_and_table() -> None:
    source = _source()
    assert source["status"] == "candidate"
    assert source["license_url"].endswith("ETALAB-Licence-Ouverte-v2.0.pdf")
    assert "Licence Ouverte v2.0" in source["attribution"]
    assert "<date>" in source["attribution"]
    assert source["discovery"]["namespace"] == "odd.odre.latest"
    assert _table()["ref"] == REF
    assert _table()["rows_estimate"] > 0


def test_discovery_reads_the_full_export() -> None:
    rows = duckdb.connect().execute(_source()["discovery"]["discover_sql"]).fetchall()
    assert rows == [("production_installations", "read_parquet", EXPORT_URL)]


def test_columns_state_types_and_units() -> None:
    hints = _table()["columns_hint"]
    assert len(hints) == 50
    assert {hint.split()[0] for hint in hints.values()} == {"VARCHAR", "DOUBLE", "BIGINT", "DATE"}
    assert set(_table()["key_columns"]) <= set(hints)
    for column in ("puismaxinstallee", "puismaxrac", "puismaxcharge"):
        assert "in kW" in hints[column]
    for column in ("energieannuelleglissanteinjectee", "energieannuelleglissanteproduite"):
        assert "in kWh" in hints[column]


def test_warnings_cover_aggregates_storage_and_scan_cost() -> None:
    warnings = " ".join(_table()["warnings"])
    assert "sum(nbinstallations), not count(*)" in warnings
    assert "codeeicresourceobject IS NOT NULL" in warnings
    assert "exclude codefiliere = 'STOCK'" in warnings
    assert "downloads the full Parquet export" in warnings


def test_validation_compares_a_filtered_export_with_the_facade() -> None:
    (validation,) = _table()["validations"]
    assert validation["id"] == REF
    assert validation["source_release_floats"] is True
    assert f"{EXPORT_URL}?where=codedepartement%3D%2275%22'" in validation["direct_sql"]
    assert f"FROM {REF}\n" in validation["odd_sql"]
    assert "WHERE codedepartement = '75'" in validation["odd_sql"]
