from __future__ import annotations

from pathlib import Path

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SAMPLE_URL = (
    "https://api.fdic.gov/banks/sod?filters=YEAR%3A2025%20AND%20STALPBR%3AAK"
    "&fields=YEAR,CERT,NAMEFULL,BRNUM,NAMEBR,UNINUMBR,CITYBR,STALPBR,ZIPBR,SIMS_LATITUDE,SIMS_LONGITUDE,DEPSUMBR"
    "&sort_by=DEPSUMBR&sort_order=DESC&limit=500&format=csv&download=false"
)
FACADE_RENAMES = {
    "YEAR": "year",
    "CERT": "cert",
    "NAMEFULL": "name_full",
    "BRNUM": "branch_number",
    "NAMEBR": "branch_name",
    "UNINUMBR": "unique_branch_number",
    "CITYBR": "city",
    "STALPBR": "state",
    "ZIPBR": "zip",
    "SIMS_LATITUDE": "latitude",
    "SIMS_LONGITUDE": "longitude",
    "DEPSUMBR": "deposits_thousands",
}
VALIDATION_COLUMNS = [
    "name_full",
    "branch_name",
    "cert",
    "branch_number",
    "city",
    "state",
    "deposits_thousands",
]


def _load_source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == "fdic.sod.branch-deposits")


def test_fdic_sod_branch_deposits_declares_bounded_csv_sql_facade() -> None:
    source = _load_source()
    table = source["tables"][0]
    validation = table["validations"][0]
    metadata = "\n".join(
        [
            source["name"],
            source["attribution"],
            table["description"],
            "\n".join(table.get("ask_for", [])),
            "\n".join(table.get("warnings", [])),
            "\n".join(table.get("columns_hint", {}).values()),
        ]
    ).casefold()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["authority"] == "Federal Deposit Insurance Corporation"
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["license_url"] == "https://www.fdic.gov/about/website-policies"
    assert source["release"]["latest"] == {
        "method": "static-bankfind-sod-api-csv-sample",
        "url": "https://api.fdic.gov/banks/sod",
    }
    # Shares the FDIC BankFind namespace so SOD branches join institutions on cert.
    assert source["discovery"]["namespace"] == "odd.fdic_bankfind.latest"
    discover_sql = source["discovery"]["discover_sql"]
    assert "'branch_deposits' AS name" in discover_sql
    assert "'sql' AS reader" in discover_sql
    assert f"read_csv_auto(''{SAMPLE_URL}'', header = true, all_varchar = true)" in discover_sql
    assert ";" not in discover_sql.rstrip().rstrip(";")
    assert table["id"] == "branch_deposits"
    assert table["ref"] == "odd.fdic_bankfind.latest.branch_deposits"
    assert any("row_count=113" in warning for warning in table["warnings"])
    assert any("76,097" in warning for warning in table["warnings"])
    assert validation["id"] == table["ref"]
    assert validation["compare"] == "exact"
    assert validation["order_by"] == ["deposits_thousands", "cert", "branch_number"]
    assert validation["limit"] == 5
    assert f"read_csv_auto('{SAMPLE_URL}', header = true, all_varchar = true)" in validation["direct_sql"]
    assert "FROM odd.fdic_bankfind.latest.branch_deposits" in validation["odd_sql"]
    for sql in (validation["direct_sql"], validation["odd_sql"]):
        for column in VALIDATION_COLUMNS:
            assert column in sql
        assert "ORDER BY TRY_CAST(deposits_thousands AS BIGINT) DESC, cert, branch_number" in sql
        assert "LIMIT 5" in sql
    for fragment in ["summary of deposits", "june 30", "thousands of dollars", "survey year", "main office"]:
        assert fragment in metadata


def test_fdic_sod_branch_deposits_renames_every_api_field() -> None:
    source = _load_source()
    discover_sql = source["discovery"]["discover_sql"]
    for api_field, column in FACADE_RENAMES.items():
        assert f"{api_field} AS {column}" in discover_sql
    assert "fields=" + ",".join(FACADE_RENAMES) + "&" in SAMPLE_URL
    direct_sql = source["tables"][0]["validations"][0]["direct_sql"]
    for api_field, column in FACADE_RENAMES.items():
        if column in VALIDATION_COLUMNS:
            assert f"{api_field} AS {column}" in direct_sql


def test_fdic_sod_branch_deposits_columns_hint_cover_facade_columns() -> None:
    source = _load_source()
    assert list(source["tables"][0]["columns_hint"]) == list(FACADE_RENAMES.values())
