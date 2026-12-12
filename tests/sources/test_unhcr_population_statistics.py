from __future__ import annotations

from pathlib import Path

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SAMPLE_URL = (
    "https://api.unhcr.org/population/v1/population/"
    "?limit=100&page=1&yearFrom=2023&yearTo=2023&coo_all=true&coa_all=true"
)
SELECTED_COLUMNS = ["year", "coo_iso", "coa_iso", "refugees", "asylum_seekers", "idps"]
COUNT_COLUMNS = [
    "refugees",
    "asylum_seekers",
    "returned_refugees",
    "idps",
    "returned_idps",
    "stateless",
    "ooc",
    "oip",
    "hst",
]


def _load_source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == "unhcr.population-statistics")


def test_unhcr_population_declares_bounded_json_facade() -> None:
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
    assert source["license_url"].startswith("https://www.unhcr.org/refugee-statistics/")
    assert "CC BY 4.0" in source["attribution"]
    assert source["release"]["latest"]["method"] == "static-unhcr-api-json-sample"
    assert source["release"]["latest"]["url"] == SAMPLE_URL
    assert source["discovery"]["namespace"] == "odd.unhcr.latest"
    assert "'sql' AS reader" in source["discovery"]["discover_sql"]
    assert f"read_json_auto(''{SAMPLE_URL}'')" in source["discovery"]["discover_sql"]
    assert table["id"] == "population"
    assert table["ref"] == "odd.unhcr.latest.population"
    assert "year range (yearFrom/yearTo)" in table["ask_for"]
    assert any("maxPages=61" in warning for warning in table["warnings"])
    assert any("TRY_CAST" in warning for warning in table["warnings"])
    assert any("end-of-year stocks" in warning for warning in table["warnings"])
    assert table["columns_hint"]["oip"].endswith("NULL when the API returns '-' (not applicable).")
    assert validation["id"] == table["ref"]
    assert validation["compare"] == "exact"
    assert validation["order_by"] == ["coo_iso", "coa_iso"]
    assert validation["limit"] == 5
    assert f"read_json_auto('{SAMPLE_URL}')" in validation["direct_sql"]
    assert "unnest(items)" in validation["direct_sql"]
    assert "FROM odd.unhcr.latest.population" in validation["odd_sql"]
    for sql in (validation["direct_sql"], validation["odd_sql"]):
        assert "ORDER BY coo_iso, coa_iso" in sql
        assert "LIMIT 5" in sql
    assert ", ".join(SELECTED_COLUMNS) in validation["odd_sql"]
    for fragment in [
        "refugee data finder",
        "country of origin",
        "country of asylum",
        "asylum_seekers",
        "stateless",
    ]:
        assert fragment in metadata


def test_unhcr_population_facade_casts_every_count_column() -> None:
    source = _load_source()
    discover_sql = source["discovery"]["discover_sql"]
    assert ";" not in discover_sql.rstrip().rstrip(";")
    for column in COUNT_COLUMNS:
        expected = f"TRY_CAST(replace(CAST(r.{column} AS VARCHAR), ''\"'', '''') AS BIGINT) AS {column}"
        assert expected in discover_sql, column


def test_unhcr_population_columns_hint_cover_facade_columns() -> None:
    source = _load_source()
    columns_hint = source["tables"][0]["columns_hint"]
    for column in ["year", "coo_iso", "coo_name", "coa_iso", "coa_name", *COUNT_COLUMNS]:
        assert column in columns_hint
