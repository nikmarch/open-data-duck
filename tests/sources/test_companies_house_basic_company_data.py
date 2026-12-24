from __future__ import annotations

import re
from pathlib import Path

import duckdb

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "companies_house.basic-company-data"
NAMESPACE = "odd.companies_house.latest"
TABLE_REF = f"{NAMESPACE}.companies"
INDEX_URL = "https://download.companieshouse.gov.uk/en_output.html"
PART_COUNT = 7
NON_STRICT_OPTIONS = "quote = '\"', escape = '\"', strict_mode = false, null_padding = true"
BLOCKED_SOURCE_SQL_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
    "getvariable", "current_setting", "duckdb_settings", "duckdb_secrets",
}


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _facade_sql(release: str = "2026-12-23") -> str:
    discover_sql = _source()["discovery"]["discover_sql"].replace("{release}", release)
    with duckdb.connect() as connection:
        rows = connection.execute(discover_sql).fetchall()
    assert [(name, reader) for name, reader, _path in rows] == [("companies", "sql")]
    return rows[0][2]


def test_companies_house_declares_one_zipfs_facade() -> None:
    source = _source()
    (table,) = source["tables"]
    validation = table["validations"][0]

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["categories"] == ["economy-labor"]
    assert source["requirements"] == {"duckdb_extensions": ["httpfs", {"name": "zipfs", "repository": "community"}]}
    assert source["discovery"]["namespace"] == NAMESPACE
    assert source["release"]["latest"]["url"] == INDEX_URL
    assert source["release"]["pinned"]["duckdb_setting"] == "companies_house_release"
    assert table["ref"] == TABLE_REF
    assert validation["id"] == TABLE_REF
    assert validation["compare"] == "exact"
    assert "INSTALL zipfs FROM community;" in validation["direct_sql"]
    assert INDEX_URL in validation["direct_sql"]
    assert NON_STRICT_OPTIONS in validation["direct_sql"]
    assert f"FROM {TABLE_REF}" in validation["odd_sql"]
    assert "zip://" not in validation["odd_sql"]


def test_companies_house_facade_unions_all_parts_with_non_strict_csv_reader() -> None:
    """Parts are split alphabetically by company name, and rows are ragged."""
    path = _facade_sql()
    assert ";" not in path
    for part in range(1, PART_COUNT + 1):
        member = f"BasicCompanyData-2026-12-23-part{part}_{PART_COUNT}"
        assert f"'zip://https://download.companieshouse.gov.uk/{member}.zip/{member}.csv'" in path
    assert f"part{PART_COUNT + 1}_" not in path
    assert f"header = true, all_varchar = true, {NON_STRICT_OPTIONS}" in path


def test_companies_house_facade_renames_all_55_columns_to_unique_snake_case() -> None:
    aliases = re.findall(r" AS ([a-z0-9_]+)(?:,|\n)", _facade_sql())
    assert len(aliases) == 55
    assert len(set(aliases)) == len(aliases)
    assert aliases[:2] == ["company_name", "company_number"]
    assert {"previous_name_10", "previous_name_10_change_date", "conf_stmt_last_made_up_date"} <= set(aliases)


def test_companies_house_columns_hint_matches_facade_aliases() -> None:
    aliases = set(re.findall(r" AS ([a-z0-9_]+)", _facade_sql()))
    assert set(_source()["tables"][0]["columns_hint"]) <= aliases


def test_companies_house_resolve_sql_picks_newest_dated_part_link() -> None:
    resolve_sql = _source()["release"]["latest"]["resolve_sql"]
    page = (
        '<a href="BasicCompanyData-2026-11-28-part1_7.zip">old</a>'
        '<a href="BasicCompanyData-2026-12-23-part1_7.zip">x</a>'
        '<a href="BasicCompanyData-2026-12-23-part1_7.zip">dup</a>'
        '<a href="BasicCompanyDataAsOneFile-2027-01-30.zip">onefile</a>'
    )
    offline = resolve_sql.replace(f"read_text('{INDEX_URL}')", f"(SELECT '{page}' AS content)")
    assert offline != resolve_sql
    with duckdb.connect() as connection:
        assert connection.execute(offline).fetchall() == [("2026-12-23",)]


def test_companies_house_facade_casts_dates_and_counts(tmp_path: Path) -> None:
    """Run the facade SELECT over a local two-row ragged CSV to prove the casts."""
    header = (
        "CompanyName, CompanyNumber,RegAddress.CareOf,RegAddress.POBox,RegAddress.AddressLine1, RegAddress.AddressLine2,"
        "RegAddress.PostTown,RegAddress.County,RegAddress.Country,RegAddress.PostCode,CompanyCategory,CompanyStatus,"
        "CountryOfOrigin,DissolutionDate,IncorporationDate,Accounts.AccountRefDay,Accounts.AccountRefMonth,"
        "Accounts.NextDueDate,Accounts.LastMadeUpDate,Accounts.AccountCategory,Returns.NextDueDate,Returns.LastMadeUpDate,"
        "Mortgages.NumMortCharges,Mortgages.NumMortOutstanding,Mortgages.NumMortPartSatisfied,Mortgages.NumMortSatisfied,"
        "SICCode.SicText_1,SICCode.SicText_2,SICCode.SicText_3,SICCode.SicText_4,LimitedPartnerships.NumGenPartners,"
        "LimitedPartnerships.NumLimPartners,URI,"
        + ",".join(f" PreviousName_{n}.CONDATE, PreviousName_{n}.CompanyName" for n in range(1, 11))
        + ",ConfStmtNextDueDate, ConfStmtLastMadeUpDate"
    )
    full = (
        '"ASTRAZENECA PLC","02723534","","","1 FRANCIS CRICK AVENUE","","CAMBRIDGE","","UNITED KINGDOM","CB2 0AA",'
        '"Public Limited Company","Active","United Kingdom","","17/06/1992","31","12","30/06/2027","31/12/2025","GROUP",'
        '"","","1","0","0","1","21100 - Manufacture of basic pharmaceutical products","","","","0","0",'
        '"http://business.data.gov.uk/id/company/02723534","20/05/1993","ZENECA GROUP PLC"'
        + ',""' * 18
        + ',"25/06/2027","11/06/2026"'
    )
    ragged = '"! LTD","08209948","","","9 PRINCES SQUARE","","HARROGATE","","ENGLAND","HG1 1ND"'
    sample = tmp_path / "basic_company_data_sample.csv"
    sample.write_text("\n".join([header, full, ragged]) + "\n", encoding="utf-8")
    path = _facade_sql()
    local = re.sub(r"read_csv\(\[[^\]]+\]", f"read_csv(['{sample.as_posix()}']", path, count=1)
    assert local != path
    with duckdb.connect() as connection:
        rows = connection.execute(
            "SELECT company_number, incorporation_date::VARCHAR, accounts_ref_day, mortgages_num_charges, "
            "previous_name_1, previous_name_1_change_date::VARCHAR, reg_address_care_of, conf_stmt_next_due_date::VARCHAR "
            f"FROM ({local}) ORDER BY company_number"
        ).fetchall()
    assert rows == [
        ("02723534", "1992-06-17", 31, 1, "ZENECA GROUP PLC", "1993-05-20", None, "2027-06-25"),
        ("08209948", None, None, None, None, None, None, None),
    ]


def test_companies_house_source_controlled_sql_avoids_native_blocked_tokens() -> None:
    source = _source()
    for sql in [source["discovery"]["discover_sql"], source["release"]["latest"]["resolve_sql"], _facade_sql()]:
        tokens = set(re.findall(r"[A-Za-z0-9_]+", sql.lower()))
        assert not tokens & BLOCKED_SOURCE_SQL_TOKENS


def test_companies_house_facade_sql_parses_offline() -> None:
    with duckdb.connect() as connection:
        row = connection.execute("SELECT json_serialize_sql(?::VARCHAR)", [_facade_sql()]).fetchone()
    assert row is not None
    assert '"error":false' in row[0].replace(" ", "")


def test_companies_house_warnings_cover_scope_size_and_personal_data() -> None:
    table = _source()["tables"][0]
    text = "\n".join(table["warnings"]).casefold()
    for phrase in ("dissolved", "officers", "monthly", "7 zip parts", "strict_mode = false", "personal data"):
        assert phrase in text
