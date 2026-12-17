from __future__ import annotations

import re
from pathlib import Path

import duckdb

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "electoral_commission.donations"
NAMESPACE = "odd.electoral_commission.latest"
EXPORT_BASE = "https://search.electoralcommission.org.uk/api/csv/"
URLS = {
    "donations": (
        f"{EXPORT_BASE}Donations?query=&sort=AcceptedDate&order=desc&date=Accepted"
        "&from=2025-01-01&to=2025-12-31&prePoll=true&postPoll=true"
        "&register=gb&register=ni&register=none&isIrishSourceYes=true&isIrishSourceNo=true"
        "&includeOutsideSection75=true"
    ),
    "loans": f"{EXPORT_BASE}Loans?query=&sort=StartDate&order=desc",
}
BLOCKED_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
    "getvariable", "current_setting", "duckdb_settings", "duckdb_secrets",
}


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _tables() -> dict[str, dict]:
    return {table["id"]: table for table in _source()["tables"]}


def _discovery_rows() -> dict[str, tuple]:
    discover_sql = _source()["discovery"]["discover_sql"]
    rows = duckdb.connect().execute(discover_sql.rstrip().rstrip(";")).fetchall()
    return {row[0]: row for row in rows}


def _tokens(sql: str) -> set[str]:
    return set(re.findall(r"[A-Za-z0-9_]+", sql.lower()))


def test_electoral_commission_is_an_ogl_keyless_csv_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["authority"].startswith("The Electoral Commission (UK)")
    assert "PPERA" in source["authority"]
    assert source["license_url"] == "https://www.nationalarchives.gov.uk/doc/open-government-licence/version/3/"
    assert "Open Government Licence v3.0" in source["attribution"]
    assert "© Electoral Commission and/or database right" in source["attribution"]
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert "auth" not in source
    assert source["discovery"]["namespace"] == NAMESPACE
    assert list(_tables()) == ["donations", "loans"]


def test_electoral_commission_discovery_is_safe_source_controlled_sql() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]

    assert not _tokens(discover_sql) & BLOCKED_TOKENS
    assert discover_sql.count(";") == 1

    rows = _discovery_rows()
    assert list(rows) == list(URLS)
    for name, (_, reader, path) in rows.items():
        assert reader == "sql"
        assert ";" not in path
        assert not _tokens(path) & BLOCKED_TOKENS
        assert f"FROM read_csv('{URLS[name]}', header = true, all_varchar = true)" in path
        # Money is published as text like '£5,200.00'; dates as dd/mm/yyyy.
        assert "CAST(replace(replace(Value, '£', ''), ',', '') AS DECIMAL(14,2)) AS value_gbp" in path
        assert "'%d/%m/%Y'" in path
    # Donations must always stay sliced by date: an undated pull times out upstream.
    assert "date=Accepted&from=2025-01-01&to=2025-12-31" in rows["donations"][2]


def test_electoral_commission_facade_parses_gbp_text_dates_and_flags() -> None:
    path = _discovery_rows()["loans"][2]
    sample = (
        "(VALUES ('AL0036597', 'Party', 'Political Party', '52', NULL, NULL, ' Lender Ltd', '1', 'Company',"
        " '1026167', NULL, 'Authorised Participant Loan', 'Ended', '£1,000,000.00', 'Nil', '£655,502.74',"
        " '£387,500.00', '-£43,002.74', '01/01/1987', NULL, '28/02/2011', '30/10/2026', 'Q1 2011', NULL,"
        " 'False', NULL, 'Great Britain', 'False')) AS t(ECRef, RegulatedEntityName, RegulatedEntityType,"
        " RegulatedEntityId, AccountingUnitName, AccountingUnitId, LoanParticipantName, LoanParticipantId,"
        " LoanParticipantType, CompanyRegistrationNumber, Postcode, LoanType, LoanStatus, Value,"
        " RateOfInterestDescription, AmountRepaid, AmountConverted, AmountOutstanding, StartDate, EndDate,"
        " DateRepaid, DateEcLastNotified, ReportingPeriodName, IsReportedPrePoll, IsAggregation,"
        " CampaigningName, RegisterName, IsIrishSource)"
    )
    local_sql = path[: path.index("FROM read_csv(")] + "FROM " + sample
    con = duckdb.connect()
    row = con.execute(
        "SELECT loan_participant_name, value_gbp::VARCHAR, amount_outstanding_gbp::VARCHAR,"
        " start_date::VARCHAR, end_date, date_repaid::VARCHAR, is_aggregation, is_reported_pre_poll"
        f" FROM ({local_sql})"
    ).fetchone()

    assert row == ("Lender Ltd", "1000000.00", "-43002.74", "1987-01-01", None, "2011-02-28", False, None)


def test_electoral_commission_tables_have_matching_validation_pairs() -> None:
    for table_id, table in _tables().items():
        ref = f"{NAMESPACE}.{table_id}"
        assert table["ref"] == ref
        assert table["rows_basis"] == "full"
        assert "value_gbp" in table["columns_hint"]

        (validation,) = table["validations"]
        assert validation["id"] == ref
        assert validation["release"] == "latest"
        assert validation["source_release_floats"] is True
        assert validation["compare"] == "exact"
        assert validation["limit"] == 5

        direct_sql = validation["direct_sql"]
        odd_sql = validation["odd_sql"]
        assert f"read_csv('{URLS[table_id]}', all_varchar = true)" in direct_sql
        assert f"FROM {ref}\n" in odd_sql
        assert "read_csv" not in odd_sql
        # Same grouping, ordering and limit on both sides.
        tail = lambda sql: sql[sql.index("GROUP BY") :]
        assert tail(direct_sql) == tail(odd_sql)


def test_electoral_commission_warnings_cover_register_pitfalls() -> None:
    tables = _tables()
    donations = "\n".join(tables["donations"]["warnings"])
    assert "HTTP 524" in donations
    assert "Public Fund" in donations
    assert "PPERA" in donations
    assert "uk_parliament.election_results" in donations
    loans = "\n".join(tables["loans"]["warnings"])
    assert "free text" in loans
    assert "Authorised Participant Security" in loans
    assert "PPERA" in loans
