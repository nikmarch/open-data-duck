from __future__ import annotations

import re
from pathlib import Path

import duckdb

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "fao_ffpi.monthly"
REF = "odd.fao_ffpi.latest.monthly"
URL = "https://www.fao.org/media/docs/worldfoodsituationlibraries/wfs-library/food_price_indices_data.csv"
COLUMNS = ["month", "food_price_index", "meat", "dairy", "cereals", "oils", "sugar"]
BLOCKED_SOURCE_SQL_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
}


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _discovered() -> tuple:
    (row,) = duckdb.connect().execute(_source()["discovery"]["discover_sql"]).fetchall()
    return row


def test_fao_ffpi_declares_one_monthly_table() -> None:
    source = _source()
    (table,) = source["tables"]
    assert source["status"] == "candidate"
    assert table["ref"] == REF
    assert list(table["columns_hint"]) == COLUMNS

    name, reader, path, layer, options = _discovered()
    assert (name, reader, layer, options) == ("monthly", "sql", None, None)
    assert URL in path
    for sql in (source["discovery"]["discover_sql"], path):
        assert not BLOCKED_SOURCE_SQL_TOKENS & set(re.findall(r"[a-z0-9_]+", sql.lower()))


def test_fao_ffpi_reader_keeps_rows_with_a_stray_far_right_value(tmp_path: Path) -> None:
    padding = "," * 59
    lines = [
        f"FAO Food Price Index{',' * 65}",
        f"2014-2016=100{',' * 65}",
        f"Date,Food Price Index,Meat,Dairy,Cereals,Oils,Sugar{padding}",
        "," * 65,
        f"1990-01,64.4,74.3,53.5,64.1,44.59,87.9{padding}",
        f"1999-11,53.5,61.8,47.5,51.3,51.32,40.2{padding}65.45251348",
        f"2026-11,132.0,124.8,119.7,113.6,198.3,109.5{padding}",
    ]
    sample = tmp_path / "ffpi.csv"
    sample.write_text("\r\n".join([*lines, ""]), newline="")

    result = duckdb.connect().execute(_discovered()[2].replace(URL, str(sample)))
    assert [column[0] for column in result.description] == COLUMNS
    assert result.fetchall() == [
        ("1990-01", 64.4, 74.3, 53.5, 64.1, 44.59, 87.9),
        ("1999-11", 53.5, 61.8, 47.5, 51.3, 51.32, 40.2),
        ("2026-11", 132.0, 124.8, 119.7, 113.6, 198.3, 109.5),
    ]


def test_fao_ffpi_validation_pair_compares_the_same_rows() -> None:
    (table,) = _source()["tables"]
    (validation,) = table["validations"]
    assert validation["id"] == REF
    assert f"read_csv('{URL}'" in validation["direct_sql"]
    assert f"FROM {REF}\n" in validation["odd_sql"]
    assert validation["direct_sql"].split("WHERE")[1] == validation["odd_sql"].split("WHERE")[1]


def test_every_fao_ffpi_table_carries_the_licence_conditions() -> None:
    """The licence was accepted on condition that each table has these warnings."""
    source = _source()
    assert source["license_url"] == "https://www.fao.org/contact-us/terms/db-terms-of-use/en"
    assert source["attribution"].startswith("FAO. <YYYY")
    assert source["attribution"].endswith("Licence: CC-BY-4.0.")
    for table in source["tables"]:
        warnings = "\n".join(table["warnings"])
        assert "No commercial promotion" in warnings
        assert "No endorsement" in warnings
        assert "Citation: FAO requires this format: FAO. [YYYY" in warnings
        assert "Licence: CC-BY-4.0." in warnings
