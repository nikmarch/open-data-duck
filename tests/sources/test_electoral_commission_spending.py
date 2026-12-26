from __future__ import annotations

import csv
import re
from pathlib import Path

import duckdb

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "electoral_commission.spending"
REF = "odd.electoral_commission.latest.spending"
EXPORT = (
    "https://search.electoralcommission.org.uk/api/csv/Spending"
    "?query=&sort=DateIncurred&order=desc&period="
)
# Header of the published export. The facade maps columns by position.
HEADER = (
    "ECRef,RegulatedEntityName,ReportingPeriodName,RegulatedEntityType,TotalExpenditure,DateIncurred,"
    "ExpenseCategoryName,SupplierName,FullAddress,AmountInEngland,AmountInScotland,AmountInWales,"
    "AmountInNorthernIreland,DateOfClaimForPayment,DatePaid,RegulatedEntityId,SupplierId,JointCampaignName,"
    "UnregisteredCampaignerName,CampaigningName,IsOutsideSection75"
).split(",")
BLOCKED_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
    "getvariable", "current_setting", "duckdb_settings", "duckdb_secrets",
}


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _path() -> str:
    discover_sql = _source()["discovery"]["discover_sql"]
    ((name, reader, path),) = duckdb.connect().execute(discover_sql).fetchall()
    assert (name, reader) == ("spending", "sql")
    return path


def _tokens(sql: str) -> set[str]:
    return set(re.findall(r"[A-Za-z0-9_]+", sql.lower()))


def test_spending_is_an_ogl_keyless_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["license_url"] == "https://www.nationalarchives.gov.uk/doc/open-government-licence/version/3/"
    assert "Open Government Licence v3.0" in source["attribution"]
    assert "auth" not in source
    assert [table["ref"] for table in source["tables"]] == [REF]


def test_spending_reads_one_export_per_reporting_period() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]
    path = _path()

    assert discover_sql.count(";") == 1
    assert ";" not in path
    assert not (_tokens(discover_sql) | _tokens(path)) & BLOCKED_TOKENS

    urls = re.findall(r"read_csv\('([^']+)'", path)
    branch_ids = re.findall(r"SELECT (\d+) AS reporting_period_id", path)
    assert len(urls) == len(set(urls)) == 34
    # The constant used for pruning must match the period in the URL.
    assert urls == [f"{EXPORT}{period_id}" for period_id in branch_ids]


def test_spending_parses_published_rows(tmp_path: Path) -> None:
    rows = [
        ["SP0551373", "Conservative and Unionist Party", "Scottish Parliament election 06/05/2021", "Political Party",
         "£1,885.60", "08/02/2121", "Unsolicited material to electors", " Eagle Envelopes LTD",
         "Heritage House,\nBlackburn, BB1 2LU", "£0.00", "£1,885.60", "£0.00", "£0.00", "08/02/2121", "12/02/2021",
         "52", "65339", "", "", "", "False"],
        ["SP0000001", " Party", "Scottish Parliament election 06/05/2021", "Political Party",
         "-£5.00", "", "", "Shop", "", "£0.00", "-£5.00", "£0.00", "£0.00", "", "",
         "1", "2", "", "", "", "True"],
    ]
    sample = tmp_path / "spending.csv"
    with sample.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.writer(handle, lineterminator="\r\n")
        writer.writerow(HEADER)
        writer.writerows(rows)

    # Every branch reads the sample; the period filter must leave only one of them.
    path = re.sub(r"read_csv\('[^']+'", lambda _: f"read_csv('{sample.as_posix()}'", _path())
    con = duckdb.connect()
    result = con.execute(f"SELECT * FROM ({path}) WHERE reporting_period_id = 3766 ORDER BY ec_ref DESC")
    columns = [column[0] for column in result.description]
    first, second = (dict(zip(columns, row)) for row in result.fetchall())

    assert columns == list(_source()["tables"][0]["columns_hint"])
    assert first["reporting_period_name"] == "Scottish Parliament election 06/05/2021"
    assert first["supplier_name"] == "Eagle Envelopes LTD"
    assert first["supplier_address"] == "Heritage House,\nBlackburn, BB1 2LU"
    assert str(first["total_expenditure_gbp"]) == str(first["amount_in_scotland_gbp"]) == "1885.60"
    assert str(first["date_incurred"]) == "2121-02-08"
    assert first["is_outside_section_75"] is False
    assert second["regulated_entity_name"] == "Party"
    assert str(second["total_expenditure_gbp"]) == "-5.00"
    assert second["date_incurred"] is None
    assert second["is_outside_section_75"] is True


def test_spending_validation_pair_reads_the_same_period() -> None:
    (table,) = _source()["tables"]
    (validation,) = table["validations"]

    assert validation["id"] == REF
    assert validation["compare"] == "exact"
    assert f"read_csv('{EXPORT}3766'" in validation["direct_sql"]
    assert "reporting_period_name = 'Scottish Parliament election 06/05/2021'" in validation["odd_sql"]
    assert "SELECT 3766 AS reporting_period_id, 'Scottish Parliament election 06/05/2021'" in _path()
