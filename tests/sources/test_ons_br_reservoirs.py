from __future__ import annotations

import json
from pathlib import Path

import duckdb

from odd.registry import load_registry
from odd.source_coverage import classify_source, load_plan, source_categories


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "ons_br.reservoirs"
REF = "odd.ons_br.latest.stored_energy_by_subsystem"
FOLDER = "s3://ons-aws-prod-opendata/dataset/ear_subsistema_di/"
COLUMNS = [
    "id_subsistema",
    "nom_subsistema",
    "ear_data",
    "ear_max_subsistema",
    "ear_verif_subsistema_mwmes",
    "ear_verif_subsistema_percentual",
]


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _discovered() -> tuple:
    (row,) = duckdb.connect().execute(_source()["discovery"]["discover_sql"]).fetchall()
    return row


def test_ons_br_declares_one_table() -> None:
    source = _source()
    (table,) = source["tables"]
    assert source["status"] == "candidate"
    assert source["license_url"] == "https://opendefinition.org/licenses/cc-by/"
    assert table["ref"] == REF
    assert list(table["columns_hint"]) == COLUMNS
    assert set(table["key_columns"]) <= set(COLUMNS)


def test_ons_br_reads_every_yearly_file_from_the_bucket_region(tmp_path: Path) -> None:
    name, reader, path, layer, reader_options, table_options = _discovered()
    assert (name, reader, layer, reader_options) == ("stored_energy_by_subsystem", "read_parquet", None, None)
    assert path.startswith(FOLDER)
    # The bucket is in us-west-2; users should not have to set the region.
    assert json.loads(table_options) == {"s3_region": "us-west-2"}

    con = duckdb.connect()
    for year in (2000, 2027):
        con.execute(f"COPY (SELECT {year} AS y) TO '{tmp_path}/EAR_DIARIO_SUBSISTEMA_{year}.parquet' (FORMAT parquet)")
    rows = con.execute(f"SELECT y FROM read_parquet('{path.replace(FOLDER, f'{tmp_path}/')}') ORDER BY y").fetchall()
    assert rows == [(2000,), (2027,)]


def test_ons_br_is_not_the_uk_statistics_office() -> None:
    """`ons.` is the UK Office for National Statistics; the prefixes must not mix."""
    plan = load_plan(Path("docs/source-coverage.yml"))
    assert classify_source(SOURCE_ID, source_categories(SOURCE_ID), plan.classify) == ("energy", "emerging-national")


def test_ons_br_warns_about_the_padded_code_and_text_date() -> None:
    (table,) = _source()["tables"]
    warnings = "\n".join(table["warnings"])
    assert "trim(id_subsistema) = 'S'" in warnings
    assert "ear_data::DATE" in warnings


def test_ons_br_validation_pair_compares_the_same_rows() -> None:
    (table,) = _source()["tables"]
    (validation,) = table["validations"]
    assert validation["id"] == REF
    assert "EAR_DIARIO_SUBSISTEMA_2024.parquet" in validation["direct_sql"]
    assert f"FROM {REF}\n" in validation["odd_sql"]
    assert validation["direct_sql"].split("WHERE")[1] == validation["odd_sql"].split("WHERE")[1]
