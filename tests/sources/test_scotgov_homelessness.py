from __future__ import annotations

from pathlib import Path

import duckdb

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "scotgov.homelessness"
NAMESPACE = "odd.scotgov.latest"
URLS = {
    "homelessness_applications": "https://data.gov.scot/dataset/homelessness_applications/resource/e056ec91-b993-469c-8afb-39cf4d4f9222/download",
    "temporary_accommodation": "https://data.gov.scot/dataset/temporary_accommodation_statistics/resource/0ef52b1b-8730-43f2-bfcc-2b1e32867531/download",
}
HEADER = "GeographyCode,GeographyName,GeographyType,DateCode,Measurement,Units,Value"
SAMPLES = {
    "homelessness_applications": (
        f"{HEADER},Application Type\n"
        "S92000003,Scotland,Country,2024/2025,Count,Applications,40688,All applications\n"
        "S92000003,Scotland,Country,2024/2025,Ratio,Applications,7,All applications\n"
    ),
    "temporary_accommodation": (
        f"{HEADER}\n"
        "S12000049,Glasgow City,Council Areas,2025,Count,Households,4127\n"
        "S12000049,Glasgow City,Council Areas,2025,Ratio,Households,6\n"
    ),
}
EXPECTED = {
    "homelessness_applications": [("S92000003", "Scotland", "Country", "2024/2025", "All applications", 40688)],
    "temporary_accommodation": [("S12000049", "Glasgow City", "Council Areas", 2025, 4127)],
}


def _load_source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def test_scotgov_homelessness_declares_ogl_csv_facades() -> None:
    source = _load_source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["license_url"] == "https://www.nationalarchives.gov.uk/doc/open-government-licence/version/3/"
    assert "Open Government Licence v3.0" in source["attribution"]
    assert "Scottish Government" in source["attribution"]
    assert source["discovery"]["namespace"] == NAMESPACE
    assert source["discovery"]["force_download"] is True
    assert [table["id"] for table in source["tables"]] == list(URLS)


def test_scotgov_homelessness_tables_have_validation_pairs() -> None:
    for table in _load_source()["tables"]:
        assert table["ref"] == f"{NAMESPACE}.{table['id']}"
        (validation,) = table["validations"]
        assert validation["id"] == table["ref"]
        assert validation["compare"] == "exact"
        assert URLS[table["id"]] in validation["direct_sql"]
        assert "SET force_download = true;" in validation["direct_sql"]
        assert f"FROM {table['ref']}" in validation["odd_sql"]


def test_scotgov_homelessness_facade_sql_renames_columns_and_keeps_counts(tmp_path: Path) -> None:
    source = _load_source()
    tables = {table["id"]: table for table in source["tables"]}
    con = duckdb.connect()
    rows = con.execute(source["discovery"]["discover_sql"]).fetchall()
    assert [row[0] for row in rows] == list(URLS)

    for name, reader, sql, _layer, _options in rows:
        assert reader == "sql"
        assert URLS[name] in sql
        sample = tmp_path / f"{name}.csv"
        sample.write_text(SAMPLES[name])
        result = con.execute(sql.replace(URLS[name], str(sample)))
        assert [column[0] for column in result.description] == list(tables[name]["columns_hint"])
        assert result.fetchall() == EXPECTED[name]


def test_scotgov_homelessness_warns_about_double_counting() -> None:
    tables = {table["id"]: " ".join(table["warnings"]) for table in _load_source()["tables"]}
    assert "Filter application_type" in tables["homelessness_applications"]
    assert "snapshot on 31 March" in tables["temporary_accommodation"]
    assert all("sum of the 32 council areas" in warnings for warnings in tables.values())
