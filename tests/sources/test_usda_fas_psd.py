from __future__ import annotations

import json
import re
from pathlib import Path

import duckdb

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "usda.fas.psd"
TABLE_REF = "odd.usda_fas_psd.latest.psd_alldata"
ZIP_URL = "https://apps.fas.usda.gov/psdonline/downloads/psd_alldata_csv.zip"
MEMBER_PATH = f"zip://{ZIP_URL}/psd_alldata.csv"
EXPECTED_COLUMNS = {
    "Commodity_Code": "VARCHAR",
    "Commodity_Description": "VARCHAR",
    "Country_Code": "VARCHAR",
    "Country_Name": "VARCHAR",
    "Market_Year": "BIGINT",
    "Calendar_Year": "BIGINT",
    "Month": "VARCHAR",
    "Attribute_ID": "VARCHAR",
    "Attribute_Description": "VARCHAR",
    "Unit_ID": "VARCHAR",
    "Unit_Description": "VARCHAR",
    "Value": "DOUBLE",
}
BLOCKED_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
    "getvariable", "current_setting", "duckdb_settings", "duckdb_secrets",
}


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _discovered_row() -> tuple:
    rows = duckdb.connect().execute(_source()["discovery"]["discover_sql"]).fetchall()
    assert len(rows) == 1
    return rows[0]


def test_usda_fas_psd_is_a_cc_by_rolling_zipfs_source() -> None:
    source = _source()
    table = source["tables"][0]

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["requirements"] == {
        "duckdb_extensions": ["httpfs", {"name": "zipfs", "repository": "community"}]
    }
    assert source["license_url"] == "https://creativecommons.org/licenses/by/4.0/"
    assert "CC BY 4.0" in source["attribution"]
    assert "PSD" in source["attribution"]
    assert source["release"]["latest"] == {"method": "static-rolling-zip", "url": ZIP_URL}
    assert source["discovery"]["namespace"] == "odd.usda_fas_psd.latest"

    assert len(source["tables"]) == 1
    assert table["id"] == "psd_alldata"
    assert table["ref"] == TABLE_REF
    assert table["rows_estimate"] == 2095339
    assert set(table["columns_hint"]) == set(EXPECTED_COLUMNS)
    warnings = "\n".join(table["warnings"])
    for fragment in ["not ISO 3166", "Unit_Description", "projections", "World and European Union", "zipfs"]:
        assert fragment in warnings


def test_usda_fas_psd_discover_sql_is_sandbox_safe_and_pins_column_types(tmp_path: Path) -> None:
    discover_sql = _source()["discovery"]["discover_sql"]
    tokens = set(re.findall(r"[A-Za-z0-9_]+", discover_sql.casefold()))
    assert not tokens & BLOCKED_TOKENS

    name, reader, path, layer, reader_options = _discovered_row()
    assert (name, reader, path, layer) == ("psd_alldata", "read_csv", MEMBER_PATH, None)
    options = json.loads(reader_options)
    assert options == {"header": True, "columns": EXPECTED_COLUMNS}

    # Offline parse proof: a local CSV with the real PSD header and a zero-padded code row
    # reads back with the pinned types and keeps the codes as text.
    sample = tmp_path / "psd_alldata.csv"
    sample.write_text(
        ",".join(EXPECTED_COLUMNS)
        + "\n0410000,Wheat,AS,Australia,2020,2022,05,028,Production,08,(1000 MT),31923\n"
    )
    columns = ", ".join(f"'{k}': '{v}'" for k, v in EXPECTED_COLUMNS.items())
    query = f"SELECT * FROM read_csv('{sample.as_posix()}', header = true, columns = {{{columns}}})"
    con = duckdb.connect()
    rows = con.execute(query).fetchall()
    types = {row[0]: row[1] for row in con.execute(f"DESCRIBE {query}").fetchall()}
    assert types == EXPECTED_COLUMNS
    assert rows == [
        ("0410000", "Wheat", "AS", "Australia", 2020, 2022, "05", "028", "Production", "08", "(1000 MT)", 31923.0)
    ]


def test_usda_fas_psd_validation_pins_a_closed_marketing_year() -> None:
    validation = _source()["tables"][0]["validations"][0]

    assert validation["id"] == TABLE_REF
    assert validation["release"] == "latest"
    assert validation["compare"] == "exact"
    assert validation["order_by"] == ["Attribute_Description"]
    assert validation["limit"] == 4
    assert "INSTALL zipfs FROM community;" in validation["direct_sql"]
    assert f"read_csv('{MEMBER_PATH}')" in validation["direct_sql"]
    assert f"FROM {TABLE_REF}" in validation["odd_sql"]
    assert "zipfs" not in validation["odd_sql"]
    for sql in (validation["direct_sql"], validation["odd_sql"]):
        assert "Market_Year = 2020" in sql
        assert "Country_Code = 'AS'" in sql
        assert "Commodity_Description = 'Wheat'" in sql
