from __future__ import annotations

import os
from pathlib import Path

import duckdb
import pytest

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "fda.ndc-directory"
ARCHIVE_URL = "https://www.accessdata.fda.gov/cder/ndctext.zip"
PRODUCT_REF = "odd.fda_ndc.latest.product"
PACKAGE_REF = "odd.fda_ndc.latest.package"
READ_CSV_OPTIONS = "delim = '\\t', quote = '', header = true, encoding = 'windows-1252', all_varchar = true"


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def test_fda_ndc_directory_declares_product_and_package_zipfs_facades() -> None:
    source = _source()
    tables = {table["id"]: table for table in source["tables"]}
    product = tables["product"]
    package = tables["package"]
    product_validation = product["validations"][0]
    package_validation = package["validations"][0]

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["license_url"] == "https://www.fda.gov/about-fda/about-website/website-policies#linking"
    assert source["requirements"] == {"duckdb_extensions": ["httpfs", {"name": "zipfs", "repository": "community"}]}
    assert source["release"]["latest"] == {"method": "static-daily-ndctext-zip", "url": ARCHIVE_URL}
    assert source["discovery"]["namespace"] == "odd.fda_ndc.latest"

    assert list(tables) == ["product", "package"]
    assert product["ref"] == PRODUCT_REF
    assert package["ref"] == PACKAGE_REF
    assert product_validation["id"] == PRODUCT_REF
    assert package_validation["id"] == PACKAGE_REF
    assert product_validation["order_by"] == ["PRODUCTID"]
    assert package_validation["order_by"] == ["PRODUCTID", "NDCPACKAGECODE"]
    assert product_validation["limit"] == 5
    assert package_validation["limit"] == 5

    product_direct = product_validation["direct_sql"]
    package_direct = package_validation["direct_sql"]
    assert "INSTALL zipfs FROM community;" in product_direct
    assert f"read_csv('zip://{ARCHIVE_URL}/product.txt'" in product_direct
    assert f"read_csv('zip://{ARCHIVE_URL}/package.txt'" in package_direct
    assert READ_CSV_OPTIONS in product_direct
    assert READ_CSV_OPTIONS in package_direct
    assert f"FROM {PRODUCT_REF}" in product_validation["odd_sql"]
    assert f"FROM {PACKAGE_REF}" in package_validation["odd_sql"]
    assert "zip://" not in product_validation["odd_sql"]
    assert "zip://" not in package_validation["odd_sql"]

    metadata = "\n".join(
        [
            source["attribution"],
            "\n".join(product.get("warnings", [])),
            "\n".join(package.get("warnings", [])),
            "\n".join(product.get("ask_for", [])),
            "\n".join(package.get("ask_for", [])),
        ]
    ).casefold()
    for fragment in [
        "does not denote fda approval",
        "regenerated daily",
        "windows-1252",
        "yyyymmdd",
        "ndc_exclude_flag",
        "productid",
    ]:
        assert fragment in metadata


def test_fda_ndc_directory_discovery_pins_windows_1252_through_sql_reader() -> None:
    """`encoding` is not a replacement-scan reader option, so each table is a
    source-controlled `reader: sql` SELECT over read_csv. The nested SQL string
    must evaluate to a single statement with the same options as direct_sql."""
    source = _source()
    discover_sql = source["discovery"]["discover_sql"]

    assert discover_sql.count("'sql' AS reader") == 2
    assert "'product' AS name" in discover_sql
    assert "'package' AS name" in discover_sql
    # Doubled single quotes inside the outer SQL string literal.
    assert f"read_csv(''zip://{ARCHIVE_URL}/product.txt''" in discover_sql
    assert f"read_csv(''zip://{ARCHIVE_URL}/package.txt''" in discover_sql
    assert "encoding = ''windows-1252''" in discover_sql
    assert "quote = ''''" in discover_sql
    assert "delim = ''\\t''" in discover_sql

    connection = duckdb.connect()
    rows = connection.execute(discover_sql).fetchall()
    assert [(name, reader) for name, reader, _path in rows] == [("product", "sql"), ("package", "sql")]
    for _name, _reader, path in rows:
        assert ";" not in path
        assert READ_CSV_OPTIONS in path
        assert path.lstrip().upper().startswith("SELECT *")


@pytest.mark.skipif(
    os.environ.get("ODD_DUCKDB_NETWORK_TESTS") != "1",
    reason="set ODD_DUCKDB_NETWORK_TESTS=1 to read the live FDA NDC archive through community zipfs",
)
def test_fda_ndc_directory_live_files_expose_documented_columns() -> None:
    """Network smoke: both live ZIP members must still expose every column the
    registry documents, read with the exact options the facade pins."""
    source = _source()
    connection = duckdb.connect()
    connection.execute("INSTALL httpfs; LOAD httpfs; INSTALL zipfs FROM community; LOAD zipfs;")
    for table in source["tables"]:
        relation = connection.execute(
            f"SELECT * FROM read_csv('zip://{ARCHIVE_URL}/{table['id']}.txt', {READ_CSV_OPTIONS}) LIMIT 0"
        )
        observed = {column[0] for column in relation.description}
        assert set(table["columns_hint"]) <= observed, table["id"]
