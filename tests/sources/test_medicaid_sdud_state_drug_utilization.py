from __future__ import annotations

import json
import os
import re
from pathlib import Path

import duckdb
import pytest

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "medicaid.sdud.state-drug-utilization"
TABLE_REF = "odd.medicaid_sdud.x2025.state_drug_utilization"
METASTORE_URL = (
    "https://data.medicaid.gov/api/1/metastore/schemas/dataset/items/"
    "158a1baa-5506-400a-8ec3-97756f0b0536?show-reference-ids=true"
)
EXPECTED_COLUMNS = [
    "Utilization Type",
    "State",
    "NDC",
    "Labeler Code",
    "Product Code",
    "Package Size",
    "Year",
    "Quarter",
    "Suppression Used",
    "Product Name",
    "Units Reimbursed",
    "Number of Prescriptions",
    "Total Amount Reimbursed",
    "Medicaid Amount Reimbursed",
    "Non Medicaid Amount Reimbursed",
]
# Mirrors ValidateSourceControlledSql in src/open_data_duck_extension.cpp, which
# tokenizes discover_sql without respecting string literals.
NATIVE_BLOCKED_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update",
    "delete", "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum",
    "checkpoint", "getvariable", "current_setting", "duckdb_settings", "duckdb_secrets",
}


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def test_medicaid_sdud_declares_pinned_2025_csv_facade() -> None:
    source = _source()
    [table] = source["tables"]
    [validation] = table["validations"]

    assert source["status"] == "candidate"
    assert source["source_type"] == "dcat"
    assert source["license_url"] == "https://www.usa.gov/publicdomain/label/1.0/"
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["release"]["latest"]["url"] == METASTORE_URL
    assert source["discovery"]["namespace"] == "odd.medicaid_sdud.x2025"

    assert table["id"] == "state_drug_utilization"
    assert table["ref"] == TABLE_REF
    assert list(table["columns_hint"]) == EXPECTED_COLUMNS

    assert validation["id"] == TABLE_REF
    assert validation["release"] == "x2025"
    assert validation["source_release"] == "2025"
    assert validation["compare"] == "exact"
    assert validation["limit"] == 5
    assert validation["order_by"] == ["Utilization Type", "Quarter"]
    assert METASTORE_URL in validation["direct_sql"]
    assert "quote = '\"', all_varchar = true" in validation["direct_sql"]
    assert f"FROM {TABLE_REF}" in validation["odd_sql"]
    assert "read_csv" not in validation["odd_sql"]
    assert "download.medicaid.gov" not in validation["odd_sql"]

    warnings = "\n".join(table["warnings"]).casefold()
    for fragment in ["suppression used", "'xx'", "before manufacturer rebates", "510 mb", "quote"]:
        assert fragment in warnings


def test_medicaid_sdud_discovery_pins_reader_options_and_passes_native_token_check() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]

    assert METASTORE_URL in discover_sql
    assert "'read_csv' AS reader" in discover_sql
    assert "title = 'State Drug Utilization Data 2025'" in discover_sql
    assert "LIKE 'https://download.medicaid.gov/data/sdud2025%'" in discover_sql
    assert set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower())).isdisjoint(NATIVE_BLOCKED_TOKENS)
    assert ";" not in discover_sql.strip().rstrip(";")

    options_match = re.search(r"'(\{.*\})' AS reader_options", discover_sql)
    assert options_match is not None
    assert json.loads(options_match.group(1)) == {"header": True, "quote": '"', "all_varchar": True}


@pytest.mark.skipif(
    os.environ.get("ODD_DUCKDB_NETWORK_TESTS") != "1",
    reason="set ODD_DUCKDB_NETWORK_TESTS=1 to resolve the live data.medicaid.gov metastore",
)
def test_medicaid_sdud_live_discovery_resolves_csv_with_documented_columns() -> None:
    source = _source()
    connection = duckdb.connect()
    connection.execute("INSTALL httpfs; LOAD httpfs;")
    rows = connection.execute(source["discovery"]["discover_sql"]).fetchall()
    assert len(rows) == 1
    name, reader, path, layer, _options = rows[0]
    assert (name, reader, layer) == ("state_drug_utilization", "read_csv", None)
    assert re.fullmatch(r"https://download\.medicaid\.gov/data/sdud2025\w*\.csv", path)

    relation = connection.execute(
        f"""SELECT * FROM read_csv('{path}', header = true, quote = '"', all_varchar = true) LIMIT 0"""
    )
    assert [column[0] for column in relation.description] == EXPECTED_COLUMNS
