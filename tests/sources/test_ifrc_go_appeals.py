from __future__ import annotations

import re
from datetime import date
from pathlib import Path

import duckdb

from odd.registry import load_registry
from odd.source_coverage import classify_source, load_plan, source_categories


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "ifrc.go.appeals"
NAMESPACE = "odd.ifrc.latest"
REF = f"{NAMESPACE}.appeals"
CSV_URL = (
    "https://data.humdata.org/dataset/db9eb2a2-c223-4d7f-a6a1-61d27da48ab9/resource/"
    "52f38260-b4ec-452a-804a-65ccdd019b53/download/appeals_data_global.csv"
)
BLOCKED_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
    "getvariable", "current_setting", "duckdb_settings", "duckdb_secrets",
}
# The 49 upstream headers, in file order, as published on HDX (flattened GO API JSON, dotted).
UPSTREAM_COLUMNS = [
    "aid", "name", "dtype.id", "dtype.summary", "dtype.name", "dtype.translation_module_original_language",
    "atype", "atype_display", "status", "status_display", "code", "sector", "amount_requested", "amount_funded",
    "amount_potential_funding", "start_date", "end_date", "real_data_update", "created_at", "modified_at", "event",
    "needs_confirmation", "country.iso", "country.iso3", "country.id", "country.record_type",
    "country.record_type_display", "country.region", "country.independent", "country.is_deprecated", "country.fdrs",
    "country.average_household_size", "country.society_name", "country.name",
    "country.translation_module_original_language", "region.name", "region.id", "region.region_name", "region.label",
    "region.translation_module_original_language", "id", "event_details.id", "event_details.ifrc_severity_level",
    "event_details.ifrc_severity_level_display", "event_details.ifrc_severity_level_update_date",
    "event_details.updated_at", "event_details.name", "event_details.translation_module_original_language",
    "initial_num_beneficiaries",
]
FACADE_COLUMNS = [
    "id", "code", "aid", "name", "appeal_type", "status", "disaster_type", "disaster_type_id", "country_iso",
    "country_iso3", "country_name", "country_id", "national_society", "region", "sector", "start_date", "end_date",
    "amount_requested", "amount_funded", "amount_potential_funding", "initial_num_beneficiaries", "event_id",
    "event_name", "severity_level", "severity_level_update_date", "needs_confirmation", "real_data_update",
    "created_at", "modified_at",
]
# upstream header -> facade column, for the columns the facade keeps.
RENAMES = {
    "id": "id", "code": "code", "aid": "aid", "name": "name", "atype_display": "appeal_type",
    "status_display": "status", "dtype.name": "disaster_type", "dtype.id": "disaster_type_id",
    "country.iso": "country_iso", "country.iso3": "country_iso3", "country.name": "country_name",
    "country.id": "country_id", "country.society_name": "national_society", "region.region_name": "region",
    "sector": "sector", "start_date": "start_date", "end_date": "end_date", "amount_requested": "amount_requested",
    "amount_funded": "amount_funded", "amount_potential_funding": "amount_potential_funding",
    "initial_num_beneficiaries": "initial_num_beneficiaries", "event": "event_id",
    "event_details.name": "event_name", "event_details.ifrc_severity_level_display": "severity_level",
    "event_details.ifrc_severity_level_update_date": "severity_level_update_date",
    "needs_confirmation": "needs_confirmation", "real_data_update": "real_data_update",
    "created_at": "created_at", "modified_at": "modified_at",
}


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _discovery_row() -> tuple:
    discover_sql = _source()["discovery"]["discover_sql"]
    (row,) = duckdb.connect().execute(discover_sql.rstrip().rstrip(";")).fetchall()
    return row


def _local_sql(path: str, relation: str) -> str:
    read_csv = f"read_csv('{CSV_URL}', header = true, all_varchar = true)"
    assert path.count(read_csv) == 1
    return path.replace(read_csv, relation)


def _tokens(sql: str) -> set[str]:
    return set(re.findall(r"[A-Za-z0-9_]+", sql.lower()))


def test_ifrc_is_a_keyless_cc_by_igo_hdx_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "ckan"
    assert source["authority"].startswith("International Federation of Red Cross and Red Crescent Societies (IFRC)")
    assert "Humanitarian Data Exchange (HDX)" in source["authority"]
    assert source["license_url"] == "https://creativecommons.org/licenses/by/3.0/igo/legalcode"
    assert "https://go.ifrc.org/emergencies" in source["attribution"]
    assert "https://data.humdata.org/dataset/global-ifrc-appeals-data" in source["attribution"]
    assert "CC BY-IGO 3.0" in source["attribution"]
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert "auth" not in source
    assert source["release"]["latest"] == {"method": "static-url", "url": CSV_URL}
    assert source["discovery"]["namespace"] == NAMESPACE
    assert [table["id"] for table in source["tables"]] == ["appeals"]
    assert source["categories"] == ["conflict-humanitarian", "finance-fiscal"]


def test_ifrc_is_classified_as_global_conflict_humanitarian() -> None:
    plan = load_plan(Path("docs/source-coverage.yml"))
    assert classify_source(SOURCE_ID, source_categories(SOURCE_ID), plan.classify) == ("conflict-humanitarian", "global")


def test_ifrc_discovery_is_safe_source_controlled_sql() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]
    assert not _tokens(discover_sql) & BLOCKED_TOKENS
    assert discover_sql.count(";") == 1

    name, reader, path = _discovery_row()
    assert (name, reader) == ("appeals", "sql")
    assert ";" not in path
    assert not _tokens(path) & BLOCKED_TOKENS
    # Stable HDX resource URL only, never the short-lived signed S3 redirect target.
    assert f"FROM read_csv('{CSV_URL}', header = true, all_varchar = true)" in path
    assert "amazonaws" not in path
    assert "goadmin.ifrc.org" not in path
    # The 23 byte-identical repeated rows are removed in the facade.
    assert path.startswith("SELECT DISTINCT ")
    for upstream, facade in RENAMES.items():
        column = f'"{upstream}"' if "." in upstream else upstream
        assert column in path, upstream
        assert re.search(rf"\b{re.escape(facade)}(,| FROM )", path), facade
    # Always-NULL, translation-language and duplicated id/label columns are dropped on purpose.
    for dropped in ("dtype.summary", "country.average_household_size", "translation_module_original_language", "region.label"):
        assert dropped not in path, dropped


def test_ifrc_facade_dedupes_snake_cases_and_casts_the_hdx_columns() -> None:
    path = _discovery_row()[2]
    quoted = ", ".join(f'"{column}"' for column in UPSTREAM_COLUMNS)
    jamaica = (
        "('43649051101239349', 'Jamaica - Hurricane Melissa', '4', NULL, 'Cyclone', 'en', '1', 'Emergency Appeal',"
        " '0', 'Active', 'MDRJM005', 'Caribbean country cluster', '19000000.0', '13829269.746956', '13829269.746956',"
        " '2025-10-23T00:00:00Z', '2027-10-31T00:00:00Z', '2026-04-08 17:48:01+00:00',"
        " '2025-10-23 20:30:17.560723+00:00', '2026-12-25 10:30:32.740924+00:00', '7678', 'False', 'JM', 'JAM', '90',"
        " '1', 'Country', '1', 'True', 'False', 'DJM001', NULL, 'Jamaica Red Cross', 'Jamaica', 'en', '1', '1',"
        " 'Americas', 'Americas', 'en', '4123', '7678', '1', 'Orange', '2025-10-29T13:37:16Z',"
        " '2026-08-14T08:46:31.484835Z', 'Jamaica - Hurricane Melissa - October 2025', 'en', '180000')"
    )
    legacy = (
        "('10', 'Serbia and Montenegro - Floods', '12', NULL, 'Flood', 'en', '0', 'DREF', '1', 'Closed', 'MDRCS001',"
        " NULL, '0.0', '-7305.22', '-7305.22', '1999-06-26T00:00:00Z', '1999-12-31T00:00:00Z',"
        " '2020-01-01 00:00:00+00:00', '2018-01-01 00:00:00+00:00', '2018-01-01 00:00:00+00:00', NULL, 'True', 'CS',"
        " 'SCG', '12', '1', 'Country', NULL, NULL, 'False', NULL, NULL, NULL, NULL, 'en', '3', '3', 'Europe',"
        " 'Europe', 'en', '2075', NULL, NULL, NULL, NULL, NULL, NULL, NULL, '0')"
    )
    # The legacy row appears twice, exactly as HDX repeats 23 rows.
    sample = f"(SELECT * FROM (VALUES {jamaica}, {legacy}, {legacy}) AS t({quoted}))"
    local_sql = _local_sql(path, sample)
    con = duckdb.connect()
    con.execute("SET TimeZone = 'UTC'")
    described = {row[0]: row[1] for row in con.execute(f"DESCRIBE SELECT * FROM ({local_sql})").fetchall()}
    assert list(described) == FACADE_COLUMNS
    assert described["id"] == "BIGINT"
    assert described["disaster_type_id"] == "INTEGER"
    assert described["start_date"] == "DATE"
    assert described["end_date"] == "DATE"
    assert described["amount_requested"] == "DOUBLE"
    assert described["amount_funded"] == "DOUBLE"
    assert described["initial_num_beneficiaries"] == "BIGINT"
    assert described["event_id"] == "BIGINT"
    assert described["needs_confirmation"] == "BOOLEAN"
    assert described["severity_level_update_date"] == "TIMESTAMP"
    assert described["real_data_update"] == "TIMESTAMP"
    assert described["modified_at"] == "TIMESTAMP"
    assert described["country_iso3"] == "VARCHAR"

    rows = con.execute(
        "SELECT id, code, appeal_type, status, disaster_type, country_iso3, country_name, national_society, region,"
        " start_date, end_date, amount_requested, amount_funded, initial_num_beneficiaries, event_id, severity_level,"
        " needs_confirmation, CAST(real_data_update AS VARCHAR), CAST(severity_level_update_date AS VARCHAR)"
        f" FROM ({local_sql}) ORDER BY id"
    ).fetchall()
    assert rows == [
        (
            2075, "MDRCS001", "DREF", "Closed", "Flood", "SCG", None, None, "Europe",
            date(1999, 6, 26), date(1999, 12, 31), 0.0, -7305.22, 0, None, None, True, "2020-01-01 00:00:00", None,
        ),
        (
            4123, "MDRJM005", "Emergency Appeal", "Active", "Cyclone", "JAM", "Jamaica",
            "Jamaica Red Cross", "Americas", date(2025, 10, 23), date(2027, 10, 31), 19000000.0, 13829269.746956,
            180000, 7678, "Orange", False, "2026-04-08 17:48:01", "2025-10-29 13:37:16",
        ),
    ]


def test_ifrc_facade_binds_when_hdx_collapses_event_details() -> None:
    # The HDX header seems to follow the newest appeal. Without a linked emergency there, the seven
    # event_details.* columns collapse into one empty event_details column (seen 2027-01-01).
    collapsed = [column for column in UPSTREAM_COLUMNS if not column.startswith("event_details.")]
    collapsed.insert(collapsed.index("id") + 1, "event_details")
    values = {
        "id": "8468", "code": "MDRPS016", "dtype.id": "12", "country.id": "205", "event": "8215",
        "start_date": "2026-12-25T00:00:00Z", "needs_confirmation": "True",
    }
    row = ", ".join(
        f"CAST({repr(values[column]) if column in values else 'NULL'} AS VARCHAR) AS \"{column}\""
        for column in collapsed
    )
    local_sql = _local_sql(_discovery_row()[2], f"(SELECT {row})")
    con = duckdb.connect()
    described = {name: type_ for name, type_, *_ in con.execute(f"DESCRIBE {local_sql}").fetchall()}
    assert list(described) == FACADE_COLUMNS
    assert described["event_name"] == "VARCHAR"
    assert described["severity_level"] == "VARCHAR"
    assert described["severity_level_update_date"] == "TIMESTAMP"
    assert con.execute(
        "SELECT id, code, start_date, event_id, event_name, severity_level, severity_level_update_date"
        f" FROM ({local_sql})"
    ).fetchall() == [(8468, "MDRPS016", date(2026, 12, 25), 8215, None, None, None)]


def test_ifrc_table_has_matching_validation_pair() -> None:
    (table,) = _source()["tables"]
    assert table["ref"] == REF
    assert table["rows_basis"] == "full"
    assert table["rows_estimate"] > 0
    for column in FACADE_COLUMNS:
        assert column in table["columns_hint"], column
    assert set(table["columns_hint"]) == set(FACADE_COLUMNS)

    (validation,) = table["validations"]
    assert validation["id"] == REF
    assert validation["release"] == "latest"
    assert validation["source_release_floats"] is True
    assert validation["compare"] == "exact"
    assert validation["order_by"] == ["code"]
    assert validation["limit"] == 10

    direct_sql = validation["direct_sql"]
    odd_sql = validation["odd_sql"]
    assert f"read_csv('{CSV_URL}', header = true, all_varchar = true)" in direct_sql
    assert "SELECT DISTINCT" in direct_sql
    assert f"FROM {REF}\n" in odd_sql
    assert "read_csv" not in odd_sql
    assert "spatial" not in odd_sql
    # Closed 2010 operations: the amounts requested no longer move, amount_funded is kept out.
    assert "amount_funded" not in direct_sql and "amount_funded" not in odd_sql
    assert "2010" in direct_sql and "2010" in odd_sql
    tail = lambda sql: sql[sql.index("ORDER BY") :]
    assert tail(direct_sql) == tail(odd_sql)


def test_ifrc_warnings_cover_currency_dedupe_and_overlap() -> None:
    table = _source()["tables"][0]
    warnings = "\n".join(table["warnings"])
    assert "Swiss francs (CHF), not USD" in warnings
    assert "amount_funded" in warnings
    assert "repeats 23 rows" in warnings
    assert "replaced in place daily" in warnings
    assert "event_id" in warnings
    assert "XKX" in warnings
    assert "Check count(event_name)" in warnings
    assert "cerf.allocations" in warnings
    assert "ocha_fts.flows" in warnings
    assert "CC BY-IGO" in warnings
    assert any("appeal_type" in item for item in table["ask_for"])
    assert any("country_iso3" in item for item in table["ask_for"])
