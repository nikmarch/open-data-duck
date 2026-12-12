from __future__ import annotations

import json
from pathlib import Path

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "sba.ppp.foia-loans"
TABLE_REF = "odd.sba_ppp.latest.loans_150k_plus"
FILE_URL = "https://data.sba.gov/sites/default/files/distribution/SBA-OCA-2022-07-001/public_150k_plus_240930.csv"
SMOKE_FILTER = "WHERE BorrowerState = 'AK' AND InitialApprovalAmount >= 5000000"


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def test_sba_ppp_declares_pinned_vintage_csv_facade() -> None:
    source = _source()
    table = source["tables"][0]
    validation = table["validations"][0]

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["license_url"] == "https://data.sba.gov/dataset/ppp-foia"
    assert source["release"]["latest"]["method"] == "static-vintage-csv"
    assert source["release"]["latest"]["url"] == FILE_URL
    assert source["release"]["pinned"] == {"duckdb_setting": "sba_ppp_vintage", "example": "240930"}
    assert source["discovery"]["namespace"] == "odd.sba_ppp.latest"

    assert table["id"] == "loans_150k_plus"
    assert table["ref"] == TABLE_REF
    assert validation["id"] == TABLE_REF
    assert validation["source_release"] == "240930"
    assert validation["compare"] == "exact"
    assert validation["order_by"] == ["LoanNumber"]
    assert validation["limit"] == 15
    assert f"read_csv('{FILE_URL}', header = true, encoding = 'latin-1')" in validation["direct_sql"]
    assert f"FROM {TABLE_REF}" in validation["odd_sql"]
    assert SMOKE_FILTER in validation["direct_sql"]
    assert SMOKE_FILTER in validation["odd_sql"]


def test_sba_ppp_discovery_passes_latin1_encoding() -> None:
    """The PPP files are Latin-1; without `encoding` DuckDB's UTF-8 sniffer fails
    on line 18. The facade must carry the option through `reader_options` so the
    replacement scan binds the same `header` / `encoding` as the direct control."""
    source = _source()
    discover_sql = source["discovery"]["discover_sql"]

    assert "'read_csv' AS reader" in discover_sql
    assert "public_150k_plus_' || vintage || '.csv' AS path" in discover_sql
    sql_literal = "'{\"header\":true,\"encoding\":\"latin-1\"}' AS reader_options"
    assert sql_literal in discover_sql
    assert json.loads('{"header":true,"encoding":"latin-1"}') == {"header": True, "encoding": "latin-1"}


def test_sba_ppp_columns_hint_matches_published_header_names() -> None:
    """The source-contract canary compares columns_hint keys against the live
    schema, so every hinted column must be a real PPP header token."""
    source = _source()
    table = source["tables"][0]
    hints = table["columns_hint"]

    for column in [
        "LoanNumber",
        "DateApproved",
        "ProcessingMethod",
        "BorrowerName",
        "BorrowerState",
        "LoanStatus",
        "InitialApprovalAmount",
        "CurrentApprovalAmount",
        "ForgivenessAmount",
        "ForgivenessDate",
        "ServicingLenderName",
        "OriginatingLender",
        "ProjectState",
        "CD",
        "JobsReported",
        "NAICSCode",
        "PAYROLL_PROCEED",
        "REFINANCE_EIDL_PROCEED",
    ]:
        assert column in hints
    assert "BorrowerAddress" not in hints

    warnings = "\n".join(table["warnings"]).casefold()
    assert "latin-1" in warnings
    assert "452 mb" in warnings
    assert "twelve separate chunk files" in warnings
    assert "exemption 4" in warnings
    assert "240930" in warnings
    assert "borrower state" in "\n".join(table["ask_for"]).casefold()
