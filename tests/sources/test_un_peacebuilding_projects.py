from __future__ import annotations

import re
from datetime import date
from pathlib import Path

import duckdb

from odd.registry import load_registry
from odd.source_coverage import classify_source, load_plan, source_categories


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "un_peacebuilding.projects"
NAMESPACE = "odd.un_peacebuilding.latest"
REF = f"{NAMESPACE}.projects"
CSV_URL = (
    "https://data.humdata.org/dataset/72321dc6-e4da-4ac8-b15a-56b1a7bb2be2/resource/"
    "05448d82-5109-46cb-afb2-9c6182d9f9f1/download/dppa-pbfprojects.csv"
)
BLOCKED_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
    "getvariable", "current_setting", "duckdb_settings", "duckdb_secrets",
}  # fmt: skip
# The 22 upstream headers, in file order, as published on HDX.
UPSTREAM_COLUMNS = [
    "id", "project_id", "project_number", "project_name", "country_or_area", "year_of_approval",
    "project_status", "cost_extension", "approved_project_budget", "IRF_PRF", "priority_window",
    "priority_window_detail", "pbf_tor_focus_area", "pbf_tor_priority_area", "gender_marker",
    "gewe_allocation", "fund", "mptf_number", "mptf_budget", "mptf_date", "link", "last_update",
]  # fmt: skip
FACADE_COLUMNS = [column if column != "IRF_PRF" else "irf_prf" for column in UPSTREAM_COLUMNS]


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _discovery_row() -> tuple:
    discover_sql = _source()["discovery"]["discover_sql"]
    (row,) = duckdb.connect().execute(discover_sql.rstrip().rstrip(";")).fetchall()
    return row


def _tokens(sql: str) -> set[str]:
    return set(re.findall(r"[A-Za-z0-9_]+", sql.lower()))


def _facade_over_sample(rows: str) -> str:
    """The facade SQL with read_csv(<HDX url>) swapped for an all-VARCHAR VALUES relation."""
    path = _discovery_row()[2]
    quoted = ", ".join(f'"{column}"' for column in UPSTREAM_COLUMNS)
    return path[: path.index("FROM read_csv(")] + f"FROM (VALUES {rows}) AS t({quoted})"


def test_un_peacebuilding_is_a_keyless_cc_by_igo_hdx_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "ckan"
    assert source["categories"] == ["conflict-humanitarian"]
    assert source["geography"] == [{"level": "global"}]
    assert source["authority"].startswith("United Nations Peacebuilding Fund (PBF)")
    assert "Humanitarian Data Exchange (HDX)" in source["authority"]
    assert source["license_url"] == "https://creativecommons.org/licenses/by/3.0/igo/legalcode"
    assert "https://psdata.un.org" in source["attribution"]
    assert "https://data.humdata.org/dataset/dppa-pbfprojects" in source["attribution"]
    assert "CC BY-IGO 3.0" in source["attribution"]
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert "auth" not in source
    assert source["release"]["latest"] == {"method": "static-url", "url": CSV_URL}
    assert source["discovery"]["namespace"] == NAMESPACE
    assert [table["id"] for table in source["tables"]] == ["projects"]


def test_un_peacebuilding_is_classified_as_global_conflict_humanitarian() -> None:
    plan = load_plan(Path("docs/source-coverage.yml"))
    assert classify_source(SOURCE_ID, source_categories(SOURCE_ID), plan.classify) == ("conflict-humanitarian", "global")


def test_un_peacebuilding_discovery_is_safe_source_controlled_sql() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]
    assert not _tokens(discover_sql) & BLOCKED_TOKENS
    assert discover_sql.count(";") == 1

    name, reader, path = _discovery_row()
    assert (name, reader) == ("projects", "sql")
    assert ";" not in path
    assert not _tokens(path) & BLOCKED_TOKENS
    # Stable HDX resource URL only, never the short-lived signed S3 redirect target.
    assert f"FROM read_csv('{CSV_URL}', header = true, all_varchar = true)" in path
    assert "amazonaws" not in path
    # Every upstream column is read; only IRF_PRF is renamed.
    select_list = path[: path.index(" FROM read_csv(")]
    for upstream, facade in zip(UPSTREAM_COLUMNS, FACADE_COLUMNS):
        assert re.search(rf'(?<![A-Za-z0-9_]){re.escape(upstream)}(?![A-Za-z0-9_])', select_list), upstream
        assert re.search(rf"(?<![A-Za-z0-9_]){facade}(?![A-Za-z0-9_])", select_list), facade
    assert '"IRF_PRF" AS irf_prf' in path
    assert "CASE WHEN project_status = 'On Going' THEN 'Ongoing'" in path
    assert "upper(priority_window_detail) AS priority_window_detail" in path


def test_un_peacebuilding_facade_casts_and_normalises_the_hdx_columns() -> None:
    local_sql = _facade_over_sample(
        "('2', 'PBF/IRF-128 Community Violence', 'PBF/IRF-128',"
        " 'Community Violence Reduction in the Central Africa Republic (CVR-CAR)', 'Central African Republic',"
        " '2015', 'Financially Closed', 'New', '3500000.0', 'IRF', NULL, NULL, '2.3', '2', '2.0', NULL, 'PBF',"
        " '00097200', '3500000.0', '2015-11-27', 'http://mptf.undp.org/factsheet/project/00097200', '2021-07-06'),"
        " ('652', 'PBF/IRF-99 Something', 'PBF/IRF-99', 'Cost extension', 'Colombia', '2022', 'On Going', 'CE',"
        " '1499999.83', 'PRF', 'GYPI/ Transitions', 'gpi', '1.2', '1', '3.0', '450000.5', 'HDPP (PBF)',"
        " NULL, NULL, NULL, NULL, '2025-07-18'),"
        " ('496', 'HDPP-6-CA Risk', 'HDPP-6-CA', 'Risk analysis', 'Central Asia', '2020', NULL, 'New',"
        " '200000.0', NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, '2021-07-06')"
    )
    con = duckdb.connect()
    described = {row[0]: row[1] for row in con.execute(f"DESCRIBE SELECT * FROM ({local_sql})").fetchall()}
    assert list(described) == FACADE_COLUMNS
    assert described["id"] == "INTEGER"
    assert described["year_of_approval"] == "INTEGER"
    assert described["approved_project_budget"] == "DOUBLE"
    assert described["pbf_tor_priority_area"] == "INTEGER"
    assert described["gender_marker"] == "INTEGER"
    assert described["gewe_allocation"] == "DOUBLE"
    assert described["mptf_budget"] == "DOUBLE"
    assert described["mptf_date"] == "DATE"
    assert described["last_update"] == "DATE"
    assert described["mptf_number"] == "VARCHAR"
    assert described["pbf_tor_focus_area"] == "VARCHAR"

    rows = con.execute(
        "SELECT id, project_number, year_of_approval, project_status, cost_extension, approved_project_budget,"
        " irf_prf, priority_window, priority_window_detail, pbf_tor_focus_area, pbf_tor_priority_area,"
        " gender_marker, gewe_allocation, fund, mptf_number, mptf_budget, mptf_date, last_update"
        f" FROM ({local_sql}) ORDER BY id"
    ).fetchall()
    assert [row[:5] for row in rows] == [
        (2, "PBF/IRF-128", 2015, "Financially Closed", "New"),
        (496, "HDPP-6-CA", 2020, None, "New"),
        (652, "PBF/IRF-99", 2022, "Ongoing", "CE"),
    ]
    first, hdpp, extension = rows
    assert first[5:] == (
        3500000.0, "IRF", None, None, "2.3", 2, 2, None, "PBF", "00097200", 3500000.0, date(2015, 11, 27), date(2021, 7, 6),
    )  # fmt: skip
    assert extension[5:9] == (1499999.83, "PRF", "GYPI/ Transitions", "GPI")
    assert extension[9:14] == ("1.2", 1, 3, 450000.5, "HDPP (PBF)")
    assert extension[14:17] == (None, None, None)
    assert hdpp[6:17] == (None,) * 11


def test_un_peacebuilding_table_has_matching_validation_pair() -> None:
    (table,) = _source()["tables"]
    assert table["ref"] == REF
    assert table["rows_basis"] == "full"
    assert table["rows_estimate"] == 817
    assert set(table["columns_hint"]) == set(FACADE_COLUMNS)

    (validation,) = table["validations"]
    assert validation["id"] == REF
    assert validation["release"] == "latest"
    assert validation["source_release_floats"] is True
    assert validation["compare"] == "exact"
    assert validation["order_by"] == ["year_of_approval"]
    assert validation["limit"] == 9

    direct_sql = validation["direct_sql"]
    odd_sql = validation["odd_sql"]
    assert f"read_csv('{CSV_URL}', header = true, all_varchar = true)" in direct_sql
    assert "CAST(year_of_approval AS INTEGER)" in direct_sql
    assert "CAST(sum(CAST(approved_project_budget AS DOUBLE)) AS BIGINT)" in direct_sql
    assert f"FROM {REF}\n" in odd_sql
    assert "CAST(sum(approved_project_budget) AS BIGINT)" in odd_sql
    assert "read_csv" not in odd_sql
    for sql in (direct_sql, odd_sql):
        assert "WHERE country_or_area = 'Colombia'" in sql
    tail = lambda sql: sql[sql.index("GROUP BY") :]
    assert tail(direct_sql) == tail(odd_sql)


def test_un_peacebuilding_warnings_cover_grain_budget_and_coverage_gap() -> None:
    table = _source()["tables"][0]
    warnings = "\n".join(table["warnings"])
    assert "one approval, not one project" in warnings
    assert "cost_extension = 'New'" in warnings
    assert "not mptf_budget" in warnings
    assert "not money spent" in warnings
    assert "Approvals stop at 2023" in warnings
    assert "'On Going'" in warnings
    assert "not an ISO code" in warnings
    assert "A/63/818" in warnings
    assert "gewe_allocation" in warnings
    assert "un_peacekeeping.uniformed_personnel" in warnings
    assert any("cost_extension" in item for item in table["ask_for"])
    hints = table["columns_hint"]
    for code, label in (("1.1 SSR", "1.1"), ("2.3 Conflict prevention/management", "2.3"), ("4.3 Governance", "4.3")):
        assert code in hints["pbf_tor_focus_area"], label
    assert "1 Support the implementation of peace agreements" in hints["pbf_tor_priority_area"]
    assert "1 limited, 2 significant and 3 principal" in hints["gender_marker"]
