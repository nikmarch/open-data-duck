from __future__ import annotations

from pathlib import Path

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "nces.ipeds"
NAMESPACE = "odd.nces_ipeds.x2023"
HD_URL = "zip://https://nces.ed.gov/ipeds/datacenter/data/HD2023.zip/hd2023.csv"
EFFY_URL = "zip://https://nces.ed.gov/ipeds/datacenter/data/EFFY2023.zip/effy2023.csv"


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _table(source: dict, table_id: str) -> dict:
    return next(table for table in source["tables"] if table["id"] == table_id)


def test_nces_ipeds_is_a_pinned_2023_zipfs_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["requirements"] == {"duckdb_extensions": [{"name": "zipfs", "repository": "community"}]}
    assert source["release"]["latest"]["url"] == "https://nces.ed.gov/ipeds/datacenter/data/HD2023.zip"
    assert source["discovery"]["namespace"] == NAMESPACE
    assert [table["id"] for table in source["tables"]] == ["hd", "effy"]
    assert "public domain" in source["attribution"]


def test_nces_ipeds_hd_facade_matches_issue_validation_pair() -> None:
    table = _table(_source(), "hd")
    validation = table["validations"][0]

    assert table["ref"] == f"{NAMESPACE}.hd"
    assert validation["id"] == table["ref"]
    assert validation["release"] == "x2023"
    assert validation["source_release"] == "2023"
    assert validation["compare"] == "exact"
    assert validation["order_by"] == ["UNITID"]
    assert validation["limit"] == 5
    assert f"read_csv_auto('{HD_URL}')" in validation["direct_sql"]
    assert f"FROM {table['ref']}" in validation["odd_sql"]
    for sql_field in ("direct_sql", "odd_sql"):
        assert "SELECT UNITID, INSTNM, CITY, STABBR, CONTROL, ICLEVEL" in validation[sql_field]
        assert "ORDER BY UNITID" in validation[sql_field]


def test_nces_ipeds_effy_facade_is_bounded_to_one_institution() -> None:
    table = _table(_source(), "effy")
    validation = table["validations"][0]

    assert table["ref"] == f"{NAMESPACE}.effy"
    assert validation["id"] == table["ref"]
    assert validation["source_release"] == "2023"
    assert validation["order_by"] == ["UNITID", "EFFYALEV"]
    assert validation["limit"] == 5
    assert f"read_csv_auto('{EFFY_URL}')" in validation["direct_sql"]
    assert f"FROM {table['ref']}" in validation["odd_sql"]
    for sql_field in ("direct_sql", "odd_sql"):
        assert "WHERE UNITID = 100654" in validation[sql_field]


def test_nces_ipeds_discovery_exposes_both_zip_members() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]

    assert discover_sql.count("'read_csv_auto' AS reader") == 2
    assert f"'{HD_URL}' AS path" in discover_sql
    assert f"'{EFFY_URL}' AS path" in discover_sql
    assert "'hd' AS name" in discover_sql
    assert "'effy' AS name" in discover_sql


def test_nces_ipeds_columns_hint_uses_published_uppercase_header_names() -> None:
    """The source-contract canary compares columns_hint keys against the live
    schema, so every hinted column must be a real IPEDS header token."""
    source = _source()

    hd_hints = _table(source, "hd")["columns_hint"]
    for column in ["UNITID", "INSTNM", "STABBR", "FIPS", "OPEID", "SECTOR", "ICLEVEL", "CONTROL", "HBCU", "TRIBAL", "LOCALE", "C21BASIC", "CBSA", "COUNTYCD", "LONGITUD", "LATITUDE"]:
        assert column in hd_hints

    effy_hints = _table(source, "effy")["columns_hint"]
    for column in ["UNITID", "EFFYALEV", "EFFYLEV", "EFYTOTLT", "EFYTOTLM", "EFYTOTLW", "EFYAIANT", "EFYNRALT"]:
        assert column in effy_hints

    for hints in (hd_hints, effy_hints):
        assert all(column == column.upper() for column in hints)

    hd_warnings = "\n".join(_table(source, "hd")["warnings"]).casefold()
    assert "hd2023_dict" in hd_warnings
    assert "6,163" in hd_warnings
    effy_warnings = "\n".join(_table(source, "effy")["warnings"]).casefold()
    assert "effyalev" in effy_warnings
    assert "imputation" in effy_warnings
