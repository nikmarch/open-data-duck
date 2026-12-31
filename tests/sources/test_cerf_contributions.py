from __future__ import annotations

import datetime
from decimal import Decimal
from pathlib import Path

import duckdb
import pytest

from odd.registry import load_registry


CSV_URL = (
    "https://data.humdata.org/dataset/1a78d371-6d67-4208-a324-f4be6d7182c6/resource/"
    "44cdab26-e9f8-4084-a5d3-18e8fde8a3e0/download/cerf-donor-contributions.csv"
)
HEADER = (
    "contributionId,contributionCode,donor,countryCode,regionName,flagCode,flag,year,donortype,statusCode,"
    "latestDate,latestDateAsDate,activityDate,activityDateType,contributionStatus,donorpledge,donorcommitment,"
    "donorreceived,donorwriteoff,CommitmentType,AgreementFromYear,AgreementToYear,pledgeAmountUSD"
)


def _source() -> dict:
    registry = load_registry(Path("registry/sources.yml"))
    return next(source for source in registry["sources"] if source["id"] == "cerf.contributions")


def _read(tmp_path: Path, *lines: str) -> list[dict]:
    """Run the facade SQL on a local CSV and check its columns against the hints."""
    source = _source()
    con = duckdb.connect()
    ((name, reader, path),) = con.execute(source["discovery"]["discover_sql"]).fetchall()
    assert (name, reader) == ("contributions", "sql")
    assert CSV_URL in path
    sample = tmp_path / "contributions.csv"
    sample.write_bytes("\r\n".join([HEADER, *lines, ""]).encode())
    result = con.execute(f"SELECT * FROM ({path.replace(CSV_URL, str(sample))}) ORDER BY contributionId")
    columns = [column[0] for column in result.description]
    assert columns == list(source["tables"][0]["columns_hint"])
    return [dict(zip(columns, row)) for row in result.fetchall()]


def test_source_is_cc_by_igo_and_shares_the_cerf_namespace() -> None:
    source = _source()
    assert source["license_url"] == "https://creativecommons.org/licenses/by/3.0/igo/legalcode"
    assert "CC BY-IGO 3.0" in source["attribution"]
    assert source["release"]["latest"]["url"] == CSV_URL
    assert [table["ref"] for table in source["tables"]] == ["odd.cerf.latest.contributions"]


def test_paid_pledged_and_written_off_rows_are_typed(tmp_path: Path) -> None:
    paid, written_off, pledged = _read(
        tmp_path,
        "1,06-DC-AND-001,Andorra,AND,Southern Europe,https://example.org/AND.svg,,2006,Member State,3,"
        "2018-01-16T22:52:00,2018-01-16,2006-07-31T00:00:00,4,Fully Paid,25316.46,25316.46,25440.0,0.0,,,,",
        "598,12-DC-DJI-022,Djibouti,DJI,Eastern Africa,https://example.org/DJI.svg,,2012,Member State,3,"
        "2016-08-25T23:00:00,2016-08-25,,4,Write-Off,1000.0,0.0,0.0,1000.0,,,,",
        "78432,27-DC-MNE-088,Montenegro,MNE,Western Europe,https://example.org/MNE.svg,,2027,Member State,1,"
        "2026-12-22T22:30:00,2026-12-22,2026-12-14T00:00:00,2,Pledge,10964.91,10964.91,0.0,0.0,"
        "Pledge Letter,2027,2027,10964.9123",
    )
    assert (paid["donor"], paid["year"], paid["donorreceived"]) == ("Andorra", 2006, Decimal("25440.00"))
    assert paid["activityDate"] == datetime.date(2006, 7, 31)
    assert paid["latestDate"] == datetime.datetime(2018, 1, 16, 22, 52)
    assert paid["AgreementFromYear"] is None
    assert written_off["donorwriteoff"] == Decimal("1000.00")
    assert written_off["activityDate"] is None
    assert (pledged["donorpledge"], pledged["donorreceived"]) == (Decimal("10964.91"), Decimal("0.00"))
    assert pledged["pledgeAmountUSD"] == Decimal("10964.9123")
    assert (pledged["AgreementFromYear"], pledged["AgreementToYear"]) == (2027, 2027)


def test_a_new_amount_format_fails_instead_of_becoming_null(tmp_path: Path) -> None:
    with pytest.raises(duckdb.ConversionException):
        _read(
            tmp_path,
            '1,06-DC-AND-001,Andorra,AND,Southern Europe,,,2006,Member State,3,2018-01-16T22:52:00,2018-01-16,'
            '2006-07-31T00:00:00,4,Fully Paid,25316.46,25316.46,USD 25440,0.0,,,,',
        )
