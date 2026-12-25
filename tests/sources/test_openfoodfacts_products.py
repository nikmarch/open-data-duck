from __future__ import annotations

import gzip
import re
from datetime import datetime
from pathlib import Path

import duckdb

from odd.registry import load_registry
from odd.source_coverage import classify_source, load_plan, source_categories


SOURCE_ID = "openfoodfacts.products"
NAMESPACE = "odd.openfoodfacts.latest"
REF = f"{NAMESPACE}.products"
CSV_URL = "https://openfoodfacts-ds.s3.eu-west-3.amazonaws.com/en.openfoodfacts.org.products.csv.gz"
CONTRIBUTOR_COLUMNS = {"creator", "last_modified_by"}
# Every upstream column the facade names, plus a few that pass through.
SAMPLE = {
    "code": "0000101209159",
    "creator": "someone",
    "created_t": "1542737958",
    "created_datetime": "2018-11-20T18:19:18Z",
    "last_modified_t": "1774958199",
    "last_modified_datetime": "2026-03-31T11:56:39Z",
    "last_modified_by": "someone-else",
    "last_updated_t": "1790162695",
    "last_updated_datetime": "2026-09-23T11:24:55Z",
    "product_name": 'Pâte 12" noisettes',
    "serving_quantity": "35.0",
    "additives_n": "5",
    "nutriscore_score": "-3",
    "nutriscore_grade": "e",
    "nova_group": "3",
    "environmental_score_score": "68",
    "product_quantity": "850",
    "unique_scans_n": "",
    "completeness": "0.5",
    "last_image_t": "1613498801",
    "last_image_datetime": "2021-02-16T18:06:41Z",
    "energy-kcal_100g": "539",
    "sugars_100g": "56.3",
}
BLOCKED_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
    "getvariable", "current_setting", "duckdb_settings", "duckdb_secrets",
}


def _source() -> dict:
    registry = load_registry(Path("registry/sources.yml"))
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _discovery_row() -> tuple:
    discover_sql = _source()["discovery"]["discover_sql"]
    assert not set(re.findall(r"[a-z0-9_]+", discover_sql.lower())) & BLOCKED_TOKENS
    (row,) = duckdb.connect().execute(discover_sql.rstrip().rstrip(";")).fetchall()
    return row


def test_openfoodfacts_is_a_keyless_odbl_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["license_url"] == "https://opendatacommons.org/licenses/odbl/1-0/"
    assert "Open Food Facts" in source["attribution"]
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert "auth" not in source
    assert source["release"]["latest"] == {"method": "static-csv", "url": CSV_URL}
    assert source["discovery"]["namespace"] == NAMESPACE
    assert [table["id"] for table in source["tables"]] == ["products"]


def test_openfoodfacts_is_classified_as_global_food() -> None:
    plan = load_plan(Path("docs/source-coverage.yml"))
    assert classify_source(SOURCE_ID, source_categories(SOURCE_ID), plan.classify) == ("agriculture-food", "global")


def test_openfoodfacts_warning_states_licence_attribution_and_share_alike() -> None:
    (table,) = _source()["tables"]
    (licence,) = [warning for warning in table["warnings"] if warning.startswith("License:")]
    assert "Open Database License (ODbL) 1.0" in licence
    assert "Contains data from Open Food Facts (https://world.openfoodfacts.org)" in licence
    assert "derived database that you publish must stay under ODbL 1.0" in licence


def test_openfoodfacts_facade_types_and_drops_contributors(tmp_path: Path) -> None:
    name, reader, path = _discovery_row()
    assert (name, reader) == ("products", "sql")
    assert ";" not in path
    assert path.count(CSV_URL) == 1

    sample = tmp_path / "products.csv.gz"
    with gzip.open(sample, "wt", encoding="utf-8") as handle:
        handle.write("\t".join(SAMPLE) + "\n" + "\t".join(SAMPLE.values()) + "\n")
    cursor = duckdb.connect().execute(path.replace(CSV_URL, str(sample)))
    columns = [column[0] for column in cursor.description]
    (values,) = cursor.fetchall()
    row = dict(zip(columns, values))

    assert columns == [column for column in SAMPLE if column not in CONTRIBUTOR_COLUMNS]
    assert row["code"] == "0000101209159"
    assert row["product_name"] == 'Pâte 12" noisettes'
    assert row["created_t"] == 1542737958
    assert row["created_datetime"] == datetime(2018, 11, 20, 18, 19, 18)
    assert (row["nova_group"], row["nutriscore_score"], row["unique_scans_n"]) == (3, -3, None)
    assert (row["completeness"], row["energy-kcal_100g"], row["sugars_100g"]) == (0.5, 539.0, 56.3)


def test_openfoodfacts_contributor_columns_are_not_advertised() -> None:
    (table,) = _source()["tables"]
    assert not CONTRIBUTOR_COLUMNS & set(table["columns_hint"])
    assert any(all(column in warning for column in CONTRIBUTOR_COLUMNS) for warning in table["warnings"])


def test_openfoodfacts_validation_pair_is_bounded() -> None:
    (table,) = _source()["tables"]
    assert table["ref"] == REF
    assert table["rows_basis"] == "full"
    assert table["rows_estimate"] > 0

    (validation,) = table["validations"]
    assert validation["id"] == REF
    assert validation["source_release_floats"] is True
    direct_sql, odd_sql = validation["direct_sql"], validation["odd_sql"]
    assert f"FROM read_csv('{CSV_URL}'" in direct_sql
    assert f"FROM {REF}\n" in odd_sql
    assert "read_csv" not in odd_sql
    # The gzip file is 1.6 GB: the scan must stop early on both sides.
    for sql in (direct_sql, odd_sql):
        assert "  LIMIT 20000\n)\nWHERE" in sql
    assert direct_sql[direct_sql.index("LIMIT 20000") :] == odd_sql[odd_sql.index("LIMIT 20000") :]
