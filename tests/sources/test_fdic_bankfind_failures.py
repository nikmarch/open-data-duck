from __future__ import annotations

from pathlib import Path

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SAMPLE_URL = (
    "https://api.fdic.gov/banks/failures?fields=NAME,CERT,CITYST,FAILDATE,QBFASSET,QBFDEP,RESTYPE"
    "&sort_by=FAILYR&sort_order=DESC&limit=50&format=csv&download=false"
)
SELECTED_COLUMNS = [
    "name",
    "cert",
    "city_state",
    "fail_date",
    "assets_thousands",
    "deposits_thousands",
    "resolution_type",
]
RENAMES = {
    "NAME": "name",
    "CERT": "cert",
    "CITYST": "city_state",
    "FAILDATE": "fail_date",
    "QBFASSET": "assets_thousands",
    "QBFDEP": "deposits_thousands",
    "RESTYPE": "resolution_type",
}


def _load_source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == "fdic.bankfind-failures")


def test_fdic_bankfind_failures_declares_bounded_csv_sql_facade() -> None:
    source = _load_source()
    table = source["tables"][0]
    validation = table["validations"][0]
    metadata = "\n".join(
        [
            source["name"],
            source["authority"],
            source["attribution"],
            table["description"],
            "\n".join(table.get("ask_for", [])),
            "\n".join(table.get("warnings", [])),
            "\n".join(table.get("columns_hint", {}).values()),
            validation["direct_sql"],
            validation["odd_sql"],
            source["discovery"]["discover_sql"],
        ]
    ).casefold()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["license_url"] == "https://www.fdic.gov/about/website-policies"
    assert source["release"]["latest"] == {
        "method": "static-bankfind-failures-api-csv-sample",
        "url": "https://api.fdic.gov/banks/failures",
    }
    # Shares the FDIC namespace with fdic.bankfind-institutions so both tables
    # browse under odd.fdic_bankfind.latest.* and join on cert.
    assert source["discovery"]["namespace"] == "odd.fdic_bankfind.latest"
    assert "'failures' AS name" in source["discovery"]["discover_sql"]
    assert "'sql' AS reader" in source["discovery"]["discover_sql"]
    assert f"read_csv_auto(''{SAMPLE_URL}'', header = true, all_varchar = true)" in source["discovery"]["discover_sql"]
    assert ";" not in source["discovery"]["discover_sql"].rstrip().rstrip(";")
    assert table["id"] == "failures"
    assert table["ref"] == "odd.fdic_bankfind.latest.failures"
    assert "whether to join to odd.fdic_bankfind.latest.institutions on cert" in table["ask_for"]
    assert any("row_count=50" in warning for warning in table["warnings"])
    assert any("4,120 rows" in warning for warning in table["warnings"])
    assert any("M/D/YYYY" in warning for warning in table["warnings"])
    assert table["columns_hint"]["cert"].startswith("FDIC certificate number")
    assert validation["id"] == table["ref"]
    assert validation["compare"] == "exact"
    assert validation["order_by"] == ["fail_date", "cert"]
    assert validation["limit"] == 5
    assert f"read_csv_auto('{SAMPLE_URL}', header = true, all_varchar = true)" in validation["direct_sql"]
    assert "FROM odd.fdic_bankfind.latest.failures" in validation["odd_sql"]
    for sql in (validation["direct_sql"], validation["odd_sql"]):
        for column in SELECTED_COLUMNS:
            assert column in sql
        assert "ORDER BY TRY_CAST(strptime(fail_date, '%m/%d/%Y') AS DATE) DESC, cert" in sql
        assert "LIMIT 5" in sql
    for fragment in ["bank failures", "fail_date", "deposit insurance fund", "failure or assistance"]:
        assert fragment in metadata


def test_fdic_bankfind_failures_renames_every_api_field() -> None:
    source = _load_source()
    discover_sql = source["discovery"]["discover_sql"]
    direct_sql = source["tables"][0]["validations"][0]["direct_sql"]
    for api_field, column in RENAMES.items():
        assert f"{api_field} AS {column}" in discover_sql
        assert f"{api_field} AS {column}" in direct_sql
    assert "fields=" + ",".join(RENAMES) + "&" in SAMPLE_URL


def test_fdic_bankfind_failures_columns_hint_cover_selected_columns() -> None:
    source = _load_source()
    columns_hint = source["tables"][0]["columns_hint"]
    assert list(columns_hint) == SELECTED_COLUMNS


def test_fdic_bankfind_sources_share_namespace_with_distinct_tables() -> None:
    registry = load_registry(REGISTRY_PATH)
    fdic_sources = [source for source in registry["sources"] if source["id"].startswith("fdic.")]
    namespaces = {source["discovery"]["namespace"] for source in fdic_sources}
    assert namespaces == {"odd.fdic_bankfind.latest"}
    refs = sorted(table["ref"] for source in fdic_sources for table in source["tables"])
    assert refs == [
        "odd.fdic_bankfind.latest.branch_deposits",
        "odd.fdic_bankfind.latest.failures",
        "odd.fdic_bankfind.latest.institutions",
    ]
