from __future__ import annotations

import datetime
import json
import re
from pathlib import Path

import duckdb

from odd.registry import load_registry
from odd.source_sql_policy import check_source_sql

SOURCE_ID = "homeoffice.asylum-claims"
NAMESPACE = "odd.homeoffice_asylum_claims.latest"
API_URL = (
    "https://www.gov.uk/api/content/government/statistical-data-sets/immigration-system-statistics-data-tables"
)
# Attachment titles as GOV.UK prints them, with near misses that must not match.
ATTACHMENTS = {
    "Asylum summary tables, year ending September 2026": "summary.ods",
    "Asylum claims and initial decisions detailed datasets, year ending September 2026": "claims.xlsx",
    "Asylum claims awaiting a decision detailed datasets, year ending September 2026": "awaiting.xlsx",
    "Outcome analysis of asylum claims detailed datasets, year ending September 2026": "outcomes.xlsx",
    "Asylum claims certified under Section 94 detailed datasets, year ending December 2024": "section94.xlsx",
}
SHEETS = {
    "claims": ("claims.xlsx", "Data_Asy_D01", "A2:J1048576"),
    "claims_by_prior_route": ("claims.xlsx", "Data_Asy_D01a", "A2:H1048576"),
    "initial_decisions": ("claims.xlsx", "Data_Asy_D02", "A2:K1048576"),
    "awaiting_decision": ("awaiting.xlsx", "Data_Asy_D03", "A2:H1048576"),
    "claim_outcomes": ("outcomes.xlsx", "Data_Asy_D04", "A2:V1048576"),
}
OUTCOME_COLUMNS = [
    "Claims", "Initial Decisions", "Initial: Grants of Protection", "Initial: Grants of Other Leave",
    "Initial: Refusals", "Initial: Withdrawals", "Initial: Administrative Outcomes", "Initial: Not yet known",
    "Enforced Returns", "Voluntary Returns", "Assisted Returns (Subset of Voluntary Returns)",
    "Controlled Returns (Subset of Voluntary Returns)", "Other Verified Returns (Subset of Voluntary Returns)",
    "Latest: Grants of Protection", "Latest: Grants of Other Leave", "Latest: Refusals", "Latest: Withdrawals",
    "Latest: Administrative Outcomes", "Latest: Not yet known",
]  # fmt: skip
# Words the native source SQL policy rejects, also inside string literals.
BLOCKED_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
}  # fmt: skip


def _source() -> dict:
    registry = load_registry(Path("registry/sources.yml"))
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _tables() -> dict[str, dict]:
    return {table["id"]: table for table in _source()["tables"]}


def _paths(tmp_path: Path) -> dict[str, str]:
    fixture = tmp_path / "content.json"
    attachments = [{"title": title, "url": f"https://example.test/{name}"} for title, name in ATTACHMENTS.items()]
    fixture.write_text(json.dumps({"title": "x", "details": {"attachments": attachments}}), encoding="utf-8")
    sql = _source()["discovery"]["discover_sql"]
    assert sql.count(API_URL) == 1
    rows = duckdb.connect().execute(sql.replace(API_URL, str(fixture))).fetchall()
    assert len(rows) == len(SHEETS)
    assert all(reader == "sql" for _, reader, _ in rows)
    return {name: path for name, _, path in rows}


def _read(table_id: str, tmp_path: Path, upstream: dict[str, str]) -> dict:
    """Run the facade SQL on one upstream row, given as text like read_xlsx returns it."""
    connection = duckdb.connect()
    columns = ", ".join(f'"{name}" VARCHAR' for name in upstream)
    connection.execute(f"CREATE TABLE sheet ({columns})")
    connection.execute(f"INSERT INTO sheet VALUES ({', '.join('?' * len(upstream))})", list(upstream.values()))
    connection.execute("INSERT INTO sheet DEFAULT VALUES")
    sql, count = re.subn(r"read_xlsx\(.*?\)", "sheet", _paths(tmp_path)[table_id])
    assert count == 1
    result = connection.execute(sql)
    names = [column[0] for column in result.description]
    assert names == list(_tables()[table_id]["columns_hint"])
    # The blank row stands for the padding after the last row of a sheet.
    [row] = result.fetchall()
    return dict(zip(names, row))


def test_source_metadata() -> None:
    source = _source()
    assert source["status"] == "candidate"
    assert source["categories"] == ["conflict-humanitarian", "demographics"]
    assert "Crown copyright" in source["attribution"]
    assert "Open Government Licence v3.0" in source["attribution"]
    assert "open-government-licence/version/3" in source["license_url"]
    assert source["requirements"]["duckdb_extensions"] == ["httpfs", "excel"]
    assert source["discovery"]["namespace"] == NAMESPACE
    assert source["discovery"]["force_download"] is True
    assert list(_tables()) == list(SHEETS)


def test_validation_pairs_use_facades() -> None:
    for table_id, table in _tables().items():
        [validation] = table["validations"]
        assert table["ref"] == validation["id"] == f"{NAMESPACE}.{table_id}"
        assert validation["compare"] == "exact"
        # The file URL changes every quarter, so the control looks it up too.
        assert API_URL in validation["direct_sql"]
        assert f"sheet = '{SHEETS[table_id][1]}'" in validation["direct_sql"]
        assert f"FROM {table['ref']}" in validation["odd_sql"]
        assert "read_xlsx" not in validation["odd_sql"]


def test_discovery_finds_each_workbook_by_title(tmp_path: Path) -> None:
    discover_sql = _source()["discovery"]["discover_sql"]
    assert discover_sql.count(";") == 1
    paths = _paths(tmp_path)
    for sql in (discover_sql, *paths.values()):
        assert not set(re.findall(r"[a-z0-9_]+", sql.lower())) & BLOCKED_TOKENS
        # The extension refuses reader options that are not on its list, for example stop_at_empty.
        check_source_sql(SOURCE_ID, sql)
    for table_id, (workbook, sheet, cells) in SHEETS.items():
        assert paths[table_id].endswith(
            f"read_xlsx('https://example.test/{workbook}', sheet = '{sheet}', range = '{cells}', "
            "header = true, all_varchar = true) WHERE \"Nationality\" IS NOT NULL"
        )


def test_claims_and_decisions_split_quarter_and_normalize_age(tmp_path: Path) -> None:
    people = {"Age": "Unknown Age", "Sex": "Female", "Applicant type": "Main Applicant", "UASC": "Non-UASC"}
    place = {"Year": "2018", "Quarter": "2018 Q4", "Nationality": "Iran", "Region": "Middle East"}
    row = _read("claims", tmp_path, {**place, **people, "Location of claim": "At Port", "Claims": "12"})
    assert list(row.values()) == [
        2018, 4, "Iran", "Middle East", "Unknown age", "Female", "Main Applicant", "Non-UASC", "At Port", 12,
    ]  # fmt: skip
    outcome = {"Case outcome group": "Refused", "Case outcome": "Other Refusals"}
    row = _read("initial_decisions", tmp_path, {**place, **outcome, **people, "Decisions": "7"})
    assert list(row.values()) == [
        2018, 4, "Iran", "Middle East", "Refused", "Other Refusals", "Unknown age", "Female", "Main Applicant",
        "Non-UASC", 7,
    ]  # fmt: skip


def test_prior_route_columns(tmp_path: Path) -> None:
    row = _read(
        "claims_by_prior_route",
        tmp_path,
        {
            "Year": "2025", "Quarter": "2025 Q1", "Nationality": "India", "Region": "Asia South",
            "Route prior to claim group": "Visas and Other Leave", "Route prior to claim": "Work Visa",
            "Route prior to claim subgroup": "Skilled Worker", "Claims": "30",
        },
    )  # fmt: skip
    assert list(row.values()) == [
        2025, 1, "India", "Asia South", "Visas and Other Leave", "Work Visa", "Skilled Worker", 30,
    ]  # fmt: skip


def test_awaiting_decision_parses_the_date(tmp_path: Path) -> None:
    row = _read(
        "awaiting_decision",
        tmp_path,
        {
            "Date (as at...)": "30 Sep 2026", "Nationality": "Iraq", "Region": "Middle East", "Sex": "Male",
            "Applicant type": "Dependant", "Application stage": "Pending initial decision",
            "Duration": "12 months or more", "Claims": "5",
        },
    )  # fmt: skip
    assert row["as_of_date"] == datetime.date(2026, 9, 30)
    assert row["claims"] == 5


def test_claim_outcomes_keep_the_upstream_column_order(tmp_path: Path) -> None:
    counts = {name: str(index) for index, name in enumerate(OUTCOME_COLUMNS)}
    row = _read(
        "claim_outcomes", tmp_path, {"Year of Claim": "2023", "Nationality": "Iraq", "Region": "Middle East", **counts}
    )
    assert list(row.values()) == [2023, "Iraq", "Middle East", *range(len(OUTCOME_COLUMNS))]
    assert row["initial_not_yet_known"] == OUTCOME_COLUMNS.index("Initial: Not yet known")
    assert row["other_verified_returns"] == OUTCOME_COLUMNS.index("Other Verified Returns (Subset of Voluntary Returns)")
    assert row["latest_grants_protection"] == OUTCOME_COLUMNS.index("Latest: Grants of Protection")


def test_warnings_cover_pitfalls() -> None:
    warnings = {table_id: " ".join(table["warnings"]) for table_id, table in _tables().items()}
    assert "2001 has main applicants only" in warnings["claims"]
    assert "Do not divide one by the other" in warnings["claims"]
    assert "rounded" in warnings["claims_by_prior_route"]
    assert "official statistics in development" in warnings["claims_by_prior_route"]
    assert "Not every row is a decision" in warnings["initial_decisions"]
    assert "Do not add dates together" in warnings["awaiting_decision"]
    assert "stops after December 2022" in warnings["awaiting_decision"]
    assert "Main applicants only" in warnings["claim_outcomes"]
