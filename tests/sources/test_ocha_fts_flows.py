from __future__ import annotations

import re
from pathlib import Path

import duckdb

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "ocha_fts.flows"
NAMESPACE = "odd.ocha_fts.latest"
REF = f"{NAMESPACE}.flows"
CSV_URL = (
    "https://data.humdata.org/dataset/b2bbb33c-2cfb-4809-8dd3-6bbdc080cbb9/resource/"
    "92c4bc28-67fe-4974-a5c4-8bf3652ec89d/download/fts_funding_global.csv"
)
BLOCKED_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
    "getvariable", "current_setting", "duckdb_settings", "duckdb_secrets",
}
# Upstream CSV header order (35 columns, no HXL row).
UPSTREAM_COLUMNS = (
    "date, budgetYear, description, amountUSD, srcOrganization, srcOrganizationTypes, srcLocations,"
    " srcUsageYearStart, srcUsageYearEnd, destPlan, destPlanCode, destPlanId, destOrganization,"
    " destOrganizationTypes, destGlobalClusters, destLocations, destProject, destProjectCode, destEmergency,"
    " destUsageYearStart, destUsageYearEnd, contributionType, flowType, method, status, firstReportedDate,"
    " decisionDate, keywords, originalAmount, originalCurrency, exchangeRate, id, refCode, createdAt, updatedAt"
)


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _discovery_row() -> tuple:
    discover_sql = _source()["discovery"]["discover_sql"]
    (row,) = duckdb.connect().execute(discover_sql.rstrip().rstrip(";")).fetchall()
    return row


def _tokens(sql: str) -> set[str]:
    return set(re.findall(r"[A-Za-z0-9_]+", sql.lower()))


def _local_sql(path: str, values: str) -> str:
    return path[: path.index("FROM read_csv(")] + f"FROM (VALUES {values}) AS t({UPSTREAM_COLUMNS})"


def test_ocha_fts_flows_is_a_keyless_attribution_licensed_hdx_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "ckan"
    assert source["authority"].startswith("UN OCHA Financial Tracking Service (FTS)")
    assert source["license_url"] == "https://creativecommons.org/licenses/by/3.0/igo/legalcode"
    assert "CC BY-IGO 3.0" in source["attribution"]
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert "auth" not in source
    assert source["release"]["latest"]["url"] == CSV_URL
    assert source["discovery"]["namespace"] == NAMESPACE
    assert [table["id"] for table in source["tables"]] == ["flows"]


def test_ocha_fts_flows_discovery_is_safe_source_controlled_sql() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]
    assert not _tokens(discover_sql) & BLOCKED_TOKENS
    assert discover_sql.count(";") == 1

    name, reader, path = _discovery_row()
    assert (name, reader) == ("flows", "sql")
    assert ";" not in path
    assert not _tokens(path) & BLOCKED_TOKENS
    # Stable HDX resource URL only, never the short-lived signed S3 redirect target.
    assert f"FROM read_csv('{CSV_URL}', header = true, all_varchar = true)" in path
    assert "amazonaws" not in path
    for column in UPSTREAM_COLUMNS.split(", "):
        assert re.search(rf"\b{column}\b", path), column


def test_ocha_fts_flows_facade_casts_typed_columns() -> None:
    path = _discovery_row()[2]
    values = (
        "('2024-02-15', '2024', 'Emergency nutrition', '729927', 'Japan, Government of', 'Governments', 'JPN',"
        " '2024', '2024', 'Haiti Humanitarian Response Plan 2024', 'HHTI24', '1176', 'United Nations Children''s Fund',"
        " 'UN Agencies', 'Nutrition,Water Sanitation Hygiene', 'HTI', NULL, NULL, NULL, '2024', '2024', 'financial',"
        " 'Standard', 'Traditional aid', 'paid', '2024-02-14', '2024-01-30', NULL, '100000000', 'JPY', '137.0',"
        " '302802', 'JPN/2024/1', '2024-02-14', '2024-03-01'),"
        " ('1900-01-01', NULL, 'Parked parent', '-1500', 'Pooled fund', 'Pooled Funds', 'EGY,IRQ', '2015', '2016',"
        " NULL, NULL, 'Multiple', 'Several', 'NGOs', NULL, 'EGY,IRQ,JOR,LBN,TUR', NULL, NULL, NULL, '2015', '2016',"
        " NULL, 'Parked', NULL, 'commitment', NULL, NULL, NULL, NULL, NULL, NULL, '1', NULL, '2015-01-01', '2015-01-02')"
    )
    local_sql = _local_sql(path, values)
    con = duckdb.connect()
    rows = con.execute(
        "SELECT flow_id, flow_date::VARCHAR, budget_year, amount_usd, original_amount, original_currency,"
        " src_organization, dest_locations, dest_plan_code, dest_plan_id, flow_type, status"
        f" FROM ({local_sql}) ORDER BY flow_id"
    ).fetchall()
    assert rows == [
        # Parked parents can carry negative amounts and the 'Multiple' plan id placeholder.
        (1, "1900-01-01", None, -1500.0, None, None, "Pooled fund", "EGY,IRQ,JOR,LBN,TUR", None, "Multiple", "Parked",
         "commitment"),
        (302802, "2024-02-15", 2024, 729927.0, 100000000.0, "JPY", "Japan, Government of", "HTI", "HHTI24", "1176",
         "Standard", "paid"),
    ]
    types = {row[0]: row[1] for row in con.execute(f"DESCRIBE ({local_sql})").fetchall()}
    assert len(types) == 35
    assert types["flow_id"] == "BIGINT"
    for column in ("flow_date", "decision_date", "first_reported_date", "created_at", "updated_at"):
        assert types[column] == "DATE"
    for column in ("budget_year", "src_usage_year_start", "src_usage_year_end", "dest_usage_year_start",
                   "dest_usage_year_end"):
        assert types[column] == "INTEGER"
    for column in ("amount_usd", "original_amount", "exchange_rate"):
        assert types[column] == "DOUBLE"
    assert types["dest_plan_id"] == "VARCHAR"


def test_ocha_fts_flows_table_has_matching_validation_pair() -> None:
    (table,) = _source()["tables"]
    assert table["ref"] == REF
    assert table["rows_basis"] == "full"
    path = _discovery_row()[2]
    output_columns = re.findall(r" AS ([a-z_]+)(?:,| FROM)", path)
    bare = ["status", "method", "keywords", "description"]
    assert set(table["columns_hint"]) == set(output_columns) | set(bare)
    assert len(table["columns_hint"]) == 35

    (validation,) = table["validations"]
    assert validation["id"] == REF
    assert validation["release"] == "latest"
    assert validation["source_release_floats"] is True
    assert validation["compare"] == "exact"
    assert validation["order_by"] == ["flow_id"]
    assert validation["limit"] == 5

    direct_sql = validation["direct_sql"]
    odd_sql = validation["odd_sql"]
    assert f"read_csv('{CSV_URL}', all_varchar = true)" in direct_sql
    assert f"FROM {REF}\n" in odd_sql
    assert "read_csv" not in odd_sql
    tail = lambda sql: sql[sql.index("ORDER BY") :]
    assert tail(direct_sql) == tail(odd_sql)


def test_ocha_fts_flows_warnings_cover_data_quality_quirks() -> None:
    warnings = "\n".join(_source()["tables"][0]["warnings"])
    assert "Double counting" in warnings
    assert "flow_type = 'Standard'" in warnings
    assert "Do not split src_organization" in warnings
    assert "'Multiple'" in warnings
    assert "1900-01-01" in warnings
    assert "182 MB" in warnings
    assert "hdx_hapi.funding" in warnings
    assert "cerf.allocations" in warnings
