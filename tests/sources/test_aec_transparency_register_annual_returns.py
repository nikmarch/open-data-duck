from __future__ import annotations

import re
from datetime import date
from pathlib import Path

import duckdb

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "aec.transparency-register.annual-returns"
NAMESPACE = "odd.aec_transparency_register.latest"
ZIP_PATH = "zip://https://transparency.aec.gov.au/Download/AllAnnualData?f=.zip"
MEMBER_PATHS = {
    "donations_made": f"{ZIP_PATH}/Donations Made.csv",
    "detailed_receipts": f"{ZIP_PATH}/Detailed Receipts.csv",
}
COLUMNS = {
    "donations_made": {
        "financial_year": "VARCHAR",
        "donor_name": "VARCHAR",
        "donation_made_to": "VARCHAR",
        "donation_date": "DATE",
        "value_aud": "BIGINT",
    },
    "detailed_receipts": {
        "financial_year": "VARCHAR",
        "return_type": "VARCHAR",
        "recipient_name": "VARCHAR",
        "received_from": "VARCHAR",
        "receipt_type": "VARCHAR",
        "value_aud": "BIGINT",
    },
}
# Columns whose file values carry stray leading/trailing spaces; the facade trims them.
TRIMMED = {
    "donations_made": ("donor_name", "donation_made_to"),
    "detailed_receipts": ("recipient_name", "received_from"),
}
BLOCKED_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
    "getvariable", "current_setting", "duckdb_settings", "duckdb_secrets",
}


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _discovery_rows() -> dict[str, tuple]:
    discover_sql = _source()["discovery"]["discover_sql"]
    rows = duckdb.connect().execute(discover_sql.rstrip().rstrip(";")).fetchall()
    return {row[0]: row for row in rows}


def _tokens(sql: str) -> set[str]:
    return set(re.findall(r"[A-Za-z0-9_]+", sql.lower()))


def test_aec_transparency_register_is_a_cc_by_zipfs_source_with_floating_latest() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["categories"] == ["elections"]
    assert source["geography"] == [{"level": "country", "code": "AU"}]
    assert source["requirements"] == {"duckdb_extensions": ["httpfs", {"name": "zipfs", "repository": "community"}]}
    assert source["license_url"] == "https://www.aec.gov.au/footer/Copyright.htm"
    assert "Creative Commons Attribution 4.0" in source["attribution"]
    assert "transparency.aec.gov.au" in source["attribution"]
    assert source["release"]["latest"]["method"] == "static-zip-member"
    assert source["discovery"]["namespace"] == NAMESPACE
    # The host rejects HEAD and throttles bursts of range requests; the facade reads the 2.6 MB ZIP whole.
    assert source["discovery"]["force_download"] is True
    assert [table["id"] for table in source["tables"]] == ["donations_made", "detailed_receipts"]
    for table in source["tables"]:
        assert table["ref"] == f"{NAMESPACE}.{table['id']}"
        assert table["rows_estimate"] > 0
        assert table["rows_basis"] == "full"
        assert re.fullmatch(r"\d{4}-\d{2}-\d{2}", str(table["rows_as_of"]))
        assert list(table["columns_hint"]) == list(COLUMNS[table["id"]])
    for legacy_field in ("duckdb", "description", "homepage", "ai", "tags", "topics"):
        assert legacy_field not in source


def test_aec_transparency_register_discovery_is_safe_sql_reading_the_zip_members() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]

    assert not _tokens(discover_sql) & BLOCKED_TOKENS
    assert discover_sql.count(";") == 1

    rows = _discovery_rows()
    assert set(rows) == set(MEMBER_PATHS)
    for name, (_, reader, path, layer, reader_options) in rows.items():
        assert (reader, layer, reader_options) == ("sql", None, None)
        assert ";" not in path
        assert not _tokens(path) & BLOCKED_TOKENS
        assert duckdb.connect().extract_statements(path)[0].type.name == "SELECT"
        assert f"read_csv('{MEMBER_PATHS[name]}'" in path
        assert "header = true" in path
        for column, column_type in COLUMNS[name].items():
            assert f"'{column}': '{column_type}'" in path
        for column in TRIMMED[name]:
            assert f"trim({column}) AS {column}" in path
    assert "dateformat = '%d/%m/%Y'" in rows["donations_made"][2]


def test_aec_transparency_register_facade_sql_trims_names_against_a_local_sample(tmp_path: Path) -> None:
    sample = tmp_path / "Donations Made.csv"
    sample.write_text(
        '"Financial Year","Donor Name","Donation Made To","Date","Value"\r\n'
        '"2024-25"," Australian Energy Producers","Liberal Party of Australia, NSW Division","01/07/2024","5500"\r\n'
        '"2023-24","Pratt Holdings Pty Ltd","Australian Labor Party (ALP) ","11/01/2024","1000000"\r\n'
        '"1998-1999","Someone","Some Party","","100"\r\n',
        encoding="utf-8",
    )
    path = _discovery_rows()["donations_made"][2]
    local_sql = path.replace(MEMBER_PATHS["donations_made"], sample.as_posix())

    result = duckdb.connect().execute(local_sql + " ORDER BY value_aud DESC")
    assert [column[0] for column in result.description] == list(COLUMNS["donations_made"])
    rows = result.fetchall()
    assert rows[0][1:] == ("Pratt Holdings Pty Ltd", "Australian Labor Party (ALP)", date(2024, 1, 11), 1000000)
    assert rows[1][1:3] == ("Australian Energy Producers", "Liberal Party of Australia, NSW Division")
    assert rows[2][3] is None


def test_aec_transparency_register_validation_pairs_match_the_facade_sql() -> None:
    for table in _source()["tables"]:
        [validation] = table["validations"]
        path = _discovery_rows()[table["id"]][2]

        assert validation["id"] == table["ref"]
        assert validation["release"] == "latest"
        assert validation["source_release_floats"] is True
        assert validation["compare"] == "exact"
        assert validation["limit"] == 5
        assert "INSTALL zipfs FROM community" in validation["direct_sql"]
        assert "SET force_download = true;" in validation["direct_sql"]
        assert f"'{MEMBER_PATHS[table['id']]}'" in validation["direct_sql"]
        for column, column_type in COLUMNS[table["id"]].items():
            assert f"'{column}': '{column_type}'" in validation["direct_sql"]
        for column in TRIMMED[table["id"]]:
            assert f"trim({column}) AS {column}" in validation["direct_sql"]
            assert f"trim({column}) AS {column}" in path
        assert f"FROM {table['ref']}" in validation["odd_sql"]
        assert "read_csv" not in validation["odd_sql"]
        assert "zipfs" not in validation["odd_sql"]
        assert "trim(" not in validation["odd_sql"]
        for sql in (validation["direct_sql"], validation["odd_sql"]):
            assert "financial_year = '2023-24'" in sql
            assert "ORDER BY value_aud DESC" in sql


def test_aec_transparency_register_warns_about_reconciliation_and_year_labels() -> None:
    donations, receipts = _source()["tables"]
    donation_warnings = "\n".join(donations["warnings"]).casefold()
    assert "2011-12" in donation_warnings
    assert "row-for-row" in donation_warnings
    assert "threshold" in donation_warnings
    assert "?f=.zip" in donation_warnings
    receipt_warnings = "\n".join(receipts["warnings"]).casefold()
    assert "donation received" in receipt_warnings
    assert "other receipt" in receipt_warnings
    assert "never add the two tables" in receipt_warnings
    assert "2011-12" in receipt_warnings
