from __future__ import annotations

import re
from pathlib import Path

from odd.registry import load_registry
from odd.source_coverage import classify_source, load_plan, source_categories


REGISTRY_PATH = Path("registry/sources.yml")
CPP_SOURCE = Path("src/open_data_duck_extension.cpp")
SOURCE_ID = "fbi.ucr"
NAMESPACE = "odd.fbi_ucr.x2024"
TABLE_REF = f"{NAMESPACE}.estimated_crimes"
SIGNER_KEY = "additional-datasets/srs/estimated_crimes_1979_2024.csv"
SIGNER_URL = f"https://cde.ucr.cjis.gov/LATEST/s3/signedurl?key={SIGNER_KEY}"
COUNT_COLUMNS = [
    "population",
    "violent_crime",
    "homicide",
    "rape_legacy",
    "rape_revised",
    "robbery",
    "aggravated_assault",
    "property_crime",
    "burglary",
    "larceny",
    "motor_vehicle_theft",
]

# Mirrors the native ValidateSourceControlledSql token blocklist for discover_sql.
BLOCKED_SQL_TOKENS = {
    "attach",
    "detach",
    "load",
    "install",
    "create",
    "drop",
    "alter",
    "insert",
    "update",
    "delete",
    "copy",
    "export",
    "import",
    "call",
    "pragma",
    "set",
    "reset",
    "vacuum",
    "checkpoint",
    "getvariable",
    "current_setting",
    "duckdb_settings",
    "duckdb_secrets",
}


def _load_source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def test_fbi_ucr_source_is_public_domain_keyless_signed_csv() -> None:
    source = _load_source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["license_url"] == "https://www.usa.gov/government-works"
    assert "public domain" in source["attribution"].casefold()
    assert "cde.ucr.cjis.gov" in source["attribution"]
    assert "Uniform Crime Reporting" in source["authority"]
    assert "Crime Data Explorer" in source["authority"]
    assert source["release"]["latest"]["method"] == "cde-signed-url"
    assert source["release"]["latest"]["url"] == SIGNER_URL
    assert source["release"]["latest"]["source_release"] == "2024"
    assert "auth" not in source
    assert [table["id"] for table in source["tables"]] == ["estimated_crimes"]


def test_fbi_ucr_discovery_signs_the_url_with_force_download_and_a_short_cache() -> None:
    """The CDE signer is GET-only (HEAD -> 404) and its URL lives 900 s, so discovery
    must opt into force_download on ODD's own connection and expire well before 900 s."""
    source = _load_source()
    discovery = source["discovery"]
    discover_sql = discovery["discover_sql"]

    assert discovery["namespace"] == NAMESPACE
    assert discovery["force_download"] is True
    assert 60 <= discovery["cache_ttl_seconds"] < 900
    assert f"read_text('{SIGNER_URL}')" in discover_sql
    assert f"""json_extract_string(content::JSON, '$."{SIGNER_KEY}"')""" in discover_sql
    assert "'estimated_crimes' AS name" in discover_sql
    assert "'sql' AS reader" in discover_sql
    assert "WHERE url IS NOT NULL" in discover_sql
    assert discover_sql.strip().count(";") == 1 and discover_sql.strip().endswith(";")

    tokens = set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower()))
    assert not tokens & BLOCKED_SQL_TOKENS

    # The facade SQL embedded in the discovered path reads the signed URL as all-VARCHAR
    # and strips the FBI's thousands separators and padding before casting every count.
    assert "header = true, all_varchar = true" in discover_sql
    assert "CAST(year AS INTEGER) AS year" in discover_sql
    for column in COUNT_COLUMNS:
        assert f"CAST(nullif(replace(trim({column}), '','', ''''), '''') AS BIGINT) AS {column}" in discover_sql
    assert "nullif(trim(state_abbr), '''') AS state_abbr" in discover_sql
    assert "nullif(trim(state_name), '''') AS state_name" in discover_sql
    assert "nullif(trim(caveats), '''') AS caveats" in discover_sql


def test_fbi_ucr_estimated_crimes_documents_national_row_rape_definitions_and_casts() -> None:
    source = _load_source()
    table = source["tables"][0]
    validation = table["validations"][0]
    metadata = "\n".join(
        [
            table["description"],
            "\n".join(table["ask_for"]),
            "\n".join(table["warnings"]),
            "\n".join(table["columns_hint"].values()),
        ]
    ).casefold()

    assert table["ref"] == TABLE_REF
    assert table["rows_estimate"] > 0
    assert table["rows_basis"] == "full"
    assert list(table["columns_hint"]) == ["year", "state_abbr", "state_name", *COUNT_COLUMNS, "caveats"]
    assert "2,388 rows" in table["description"]
    assert "1979–2024" in table["description"]

    assert any("900 seconds" in warning and "own discovery connection" in warning for warning in table["warnings"])
    assert not any("force_download" in warning for warning in table["warnings"])
    assert any("thousands separators" in warning and "all_varchar = true" in warning for warning in table["warnings"])
    assert any("state_abbr IS NULL" in warning and "United States Total" in warning for warning in table["warnings"])
    assert any("rape_legacy" in warning and "rape_revised" in warning and "2013" in warning for warning in table["warnings"])
    assert any("estimated_crimes_1979_2025.csv" in warning for warning in table["warnings"])
    assert any("bjs.ncvs" in warning and "socrata.chicago.crimes" in warning for warning in table["warnings"])
    assert any("Smoke sample" in warning and "2,388 rows" in warning for warning in table["warnings"])
    for fragment in ["per 100,000", "imputation", "crime in the nation", "zoological police", "legacy", "revised"]:
        assert fragment in metadata

    assert validation["id"] == TABLE_REF
    assert validation["release"] == "x2024"
    assert validation["source_release"] == "2024"
    assert validation["compare"] == "exact"
    assert validation["order_by"] == ["state_abbr"]
    assert validation["limit"] == 3
    assert "SET force_download = true;" in validation["direct_sql"]
    assert f"FROM read_text('{SIGNER_URL}')" in validation["direct_sql"]
    assert "read_csv(getvariable('fbi_ucr_estimated_crimes_csv_url'), header = true, all_varchar = true)" in validation["direct_sql"]
    assert "SET force_download" not in validation["odd_sql"]
    assert f"FROM {TABLE_REF}" in validation["odd_sql"]
    assert "WHERE year = 2024 AND state_abbr IN ('CA', 'NY', 'TX')" in validation["odd_sql"]
    for sql in (validation["direct_sql"], validation["odd_sql"]):
        assert "ORDER BY state_abbr" in sql
        assert "LIMIT 3" in sql


def test_fbi_ucr_namespace_is_unique_and_classified_as_us_crime_justice() -> None:
    registry = load_registry(REGISTRY_PATH)
    namespace_refs = [
        table["ref"]
        for source in registry["sources"]
        if (source.get("discovery") or {}).get("namespace") == NAMESPACE
        for table in source["tables"]
        if table.get("ref")
    ]
    assert namespace_refs == [TABLE_REF]

    validation_ids = [
        validation["id"]
        for source in registry["sources"]
        if source["id"] == SOURCE_ID
        for table in source["tables"]
        for validation in table.get("validations", [])
    ]
    assert validation_ids == [TABLE_REF]

    plan = load_plan()
    assert classify_source(SOURCE_ID, source_categories(SOURCE_ID), plan.classify) == ("crime-justice", "us-national")


def test_native_discovery_honours_force_download_and_cache_ttl() -> None:
    """The engine half of this source: force_download is applied on ODD's own discovery
    connection (never the caller's), and the discovery cache expires per source."""
    cpp = CPP_SOURCE.read_text(encoding="utf-8")

    assert 'JsonBoolean(discovery_value, "force_download")' in cpp
    assert 'JsonNonNegativeInteger(discovery_value, "cache_ttl_seconds", 0)' in cpp
    assert 'connection.Query("SET force_download = true")' in cpp
    assert "source.discovery_cache_ttl_seconds > 0" in cpp
    assert "std::chrono::seconds(source.discovery_cache_ttl_seconds)" in cpp
    # The SET runs on the discovery Connection, after the source SQL guard, not on `context`.
    run_source_sql = cpp[cpp.index("static unique_ptr<QueryResult> RunSourceControlledSql") :]
    run_source_sql = run_source_sql[: run_source_sql.index("\n}\n")]
    # The SQL is checked against the caller's catalog, then runs on a connection into the
    # isolated discovery instance (SourceSqlSandbox), never on `context`.
    assert "ValidateSourceControlledSql(context, source.id, purpose, sql);" in run_source_sql
    assert "auto &sandbox = SourceSqlSandbox::Get(context);" in run_source_sql
    assert "auto connection_ptr = sandbox.Connect();" in run_source_sql
    assert 'connection.Query("SET force_download = true")' in run_source_sql
    assert "context.Query" not in run_source_sql
