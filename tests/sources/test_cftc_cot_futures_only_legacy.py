from __future__ import annotations

import re
from pathlib import Path

import duckdb

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "cftc.cot.futures-only-legacy"
TABLE_REF = "odd.cftc_cot.latest.futures_only"
ARCHIVE_URL = "zip://https://www.cftc.gov/files/dea/history/deacot2024.zip/annual.txt"
EXPECTED_COLUMN_COUNT = 129
BLOCKED_SOURCE_SQL_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
    "getvariable", "current_setting", "duckdb_settings", "duckdb_secrets",
}


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _discovered_path(discover_sql: str, release: str = "2024") -> str:
    """Run discover_sql offline (it touches no network) and return the nested facade SQL."""
    rows = duckdb.connect().execute(discover_sql.replace("{release}", release)).fetchall()
    assert len(rows) == 1
    name, reader, path, layer, reader_options = rows[0]
    assert name == "futures_only"
    assert reader == "sql"
    assert layer is None
    assert reader_options is None
    return path


def test_cftc_cot_futures_only_declares_pinned_year_zipfs_sql_facade() -> None:
    source = _source()
    table = source["tables"][0]
    validation = table["validations"][0]
    rendered_metadata = "\n".join(
        [
            source["name"],
            source["authority"],
            source["attribution"],
            table["description"],
            "\n".join(table.get("ask_for", [])),
            "\n".join(table.get("warnings", [])),
            "\n".join(table.get("columns_hint", {}).values()),
        ]
    ).casefold()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["requirements"] == {"duckdb_extensions": [{"name": "zipfs", "repository": "community"}]}
    assert source["license_url"] == "https://www.cftc.gov/Privacy/index.htm"
    assert "public domain" in source["attribution"]
    for legacy_field in ("duckdb", "description", "homepage", "ai", "tags", "topics"):
        assert legacy_field not in source

    assert source["release"]["latest"]["method"] == "static-cftc-cot-annual-zip"
    assert source["release"]["latest"]["url"] == "https://www.cftc.gov/files/dea/history/deacot2024.zip"
    assert source["release"]["latest"]["resolve_sql"].strip() == "SELECT '2024' AS release;"
    assert source["release"]["pinned"] == {"duckdb_setting": "cftc_cot_report_year", "example": "2024"}
    assert source["discovery"]["namespace"] == "odd.cftc_cot.latest"

    assert len(source["tables"]) == 1
    assert table["id"] == "futures_only"
    assert table["ref"] == TABLE_REF
    assert "report year" in table["ask_for"][0]
    assert any("deacot<YYYY>.zip" in warning for warning in table["warnings"])
    assert any("SET VARIABLE cftc_cot_report_year" in warning for warning in table["warnings"])
    assert any("deahistfo<YYYY>.zip" in warning for warning in table["warnings"])
    assert any("16764 rows" in warning for warning in table["warnings"])
    assert table["columns_hint"]["cftc_contract_market_code"].startswith("CFTC contract market code")
    assert table["columns_hint"]["report_date"].endswith("cast to DATE from the YYYY-MM-DD column.")

    assert validation["id"] == TABLE_REF
    assert validation["release"] == "latest"
    assert validation["source_release"] == "2024"
    assert "INSTALL zipfs FROM community;" in validation["direct_sql"]
    assert f"read_csv_auto('{ARCHIVE_URL}', header = true, all_varchar = true)" in validation["direct_sql"]
    assert 'TRY_CAST(TRIM("Open Interest (All)") AS BIGINT) AS open_interest_all' in validation["direct_sql"]
    assert 'TRY_CAST(TRIM("As of Date in Form YYYY-MM-DD") AS DATE) AS report_date' in validation["direct_sql"]
    assert f"FROM {TABLE_REF}" in validation["odd_sql"]
    assert "ORDER BY report_date DESC, cftc_contract_market_code" in validation["odd_sql"]
    assert "zipfs" not in validation["odd_sql"]
    assert validation["compare"] == "exact"
    assert validation["order_by"] == ["report_date", "cftc_contract_market_code"]
    assert validation["limit"] == 5

    for fragment in [
        "commitments of traders",
        "futures-only",
        "noncommercial",
        "commercial",
        "nonreportable",
        "open interest",
        "do not imply cftc endorsement",
    ]:
        assert fragment in rendered_metadata


def test_cftc_cot_discover_sql_is_sandbox_safe_and_pins_the_release_year() -> None:
    source = _source()
    discover_sql = source["discovery"]["discover_sql"]

    assert "{release}" in discover_sql
    assert "'sql' AS reader" in discover_sql
    assert "''zip://https://www.cftc.gov/files/dea/history/deacot' || year || '.zip/annual.txt''" in discover_sql
    assert "header = true, all_varchar = true" in discover_sql
    assert ";" not in discover_sql.rstrip().rstrip(";")
    tokens = set(re.findall(r"[A-Za-z0-9_]+", discover_sql.casefold()))
    assert not tokens & BLOCKED_SOURCE_SQL_TOKENS

    path = _discovered_path(discover_sql)
    assert ";" not in path
    assert path.lstrip().upper().startswith("WITH RAW AS")
    assert ARCHIVE_URL in path
    other_year = _discovered_path(discover_sql, release="2019")
    assert "zip://https://www.cftc.gov/files/dea/history/deacot2019.zip/annual.txt" in other_year
    assert other_year.replace("deacot2019", "deacot2024") == path


def test_cftc_cot_facade_sql_snake_cases_and_casts_every_column() -> None:
    source = _source()
    table = source["tables"][0]
    path = _discovered_path(source["discovery"]["discover_sql"])

    aliases = re.findall(r"\bAS ([a-z][a-z0-9_]*)\s*(?:,|\n)", path)
    assert len(aliases) == EXPECTED_COLUMN_COUNT
    assert len(set(aliases)) == EXPECTED_COLUMN_COUNT
    for alias in aliases:
        assert re.fullmatch(r"[a-z][a-z0-9_]*", alias), alias
    for hinted in table["columns_hint"]:
        assert hinted in aliases, hinted

    # Codes stay zero-padded text; dates and measures are cast after TRIM.
    assert 'TRIM("CFTC Contract Market Code") AS cftc_contract_market_code' in path
    assert 'TRY_CAST(TRIM("As of Date in Form YYYY-MM-DD") AS DATE) AS report_date' in path
    assert 'TRY_CAST(TRIM("Open Interest (All)") AS BIGINT) AS open_interest_all' in path
    assert 'TRY_CAST(TRIM("% of OI-Noncommercial-Long (All)") AS DOUBLE) AS pct_oi_noncommercial_long_all' in path
    assert (
        'TRY_CAST(TRIM("Concentration-Gross LT = 4 TDR-Long (All)") AS DOUBLE) '
        "AS concentration_gross_4_or_less_traders_long_all"
    ) in path
    assert (
        'TRY_CAST(TRIM("Concentration-Gross LT =4 TDR-Short(Other)") AS DOUBLE) '
        "AS concentration_gross_4_or_less_traders_short_other"
    ) in path
    assert 'TRIM("Contract Units") AS contract_units' in path

    # Offline parse proof: swap the remote archive for an empty CSV with the real CFTC header and bind the facade SQL.
    header_columns = re.findall(r'\("([^"]+)"\)', path)
    assert len(header_columns) == EXPECTED_COLUMN_COUNT
    assert len(set(header_columns)) == EXPECTED_COLUMN_COUNT
    con = duckdb.connect()
    con.execute(
        "CREATE TABLE annual AS SELECT "
        + ", ".join(f"''::VARCHAR AS \"{column}\"" for column in header_columns)
        + " LIMIT 0"
    )
    offline_sql = re.sub(r"read_csv_auto\('zip://[^']+', header = true, all_varchar = true\)", "annual", path)
    assert offline_sql != path
    described = con.execute(f"DESCRIBE {offline_sql}").fetchall()
    types = {row[0]: row[1] for row in described}
    assert list(types) == aliases
    assert types["report_date"] == "DATE"
    assert types["cftc_contract_market_code"] == "VARCHAR"
    assert types["open_interest_all"] == "BIGINT"
    assert types["pct_oi_noncommercial_long_all"] == "DOUBLE"
    assert types["traders_total_all"] == "BIGINT"
    assert types["contract_units"] == "VARCHAR"
