from __future__ import annotations

from pathlib import Path

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "nces.ccd-directory"
NAMESPACE = "odd.nces_ccd.x2024x25"
SCHOOL_URL = (
    "zip://https://nces.ed.gov/ccd/Data/zip/ccd_sch_029_2425_w_1a_073025.zip/"
    "ccd_sch_029_2425_w_1a_073025.csv"
)
LEA_URL = (
    "zip://https://nces.ed.gov/ccd/Data/zip/ccd_lea_029_2425_w_1a_073025.zip/"
    "ccd_lea_029_2425_w_1a_073025.csv"
)
READER_OPTIONS = '{"header":true,"all_varchar":true}'


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _table(source: dict, table_id: str) -> dict:
    return next(table for table in source["tables"] if table["id"] == table_id)


def test_nces_ccd_directory_is_a_pinned_2024_25_zipfs_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["requirements"] == {"duckdb_extensions": [{"name": "zipfs", "repository": "community"}]}
    assert source["license_url"] == "https://www.ed.gov/about/ed-offices/oc/notices#copyright"
    assert source["release"]["latest"]["url"] == "https://nces.ed.gov/ccd/Data/zip/ccd_sch_029_2425_w_1a_073025.zip"
    assert "'2024-25' AS release" in source["release"]["latest"]["resolve_sql"]
    assert source["discovery"]["namespace"] == NAMESPACE
    assert [table["id"] for table in source["tables"]] == ["school_directory", "lea_directory"]
    assert "public domain" in source["attribution"]
    assert "2024-25 v.1a" in source["attribution"]


def test_nces_ccd_school_directory_facade_matches_issue_validation_pair() -> None:
    table = _table(_source(), "school_directory")
    validation = table["validations"][0]

    assert table["ref"] == f"{NAMESPACE}.school_directory"
    assert validation["id"] == table["ref"]
    assert validation["release"] == "x2024x25"
    assert validation["source_release"] == "2024-25"
    assert validation["compare"] == "exact"
    assert validation["order_by"] == ["NCESSCH"]
    assert validation["limit"] == 10
    assert f"read_csv_auto('{SCHOOL_URL}', header = true, all_varchar = true)" in validation["direct_sql"]
    assert "LOAD zipfs;" in validation["direct_sql"]
    assert f"FROM {table['ref']}" in validation["odd_sql"]
    assert "zipfs" not in validation["odd_sql"]
    for sql_field in ("direct_sql", "odd_sql"):
        assert "SELECT NCESSCH, SCH_NAME, LEAID, LCITY, ST, SCH_TYPE_TEXT, CHARTER_TEXT, GSLO, GSHI, LEVEL" in validation[sql_field]
        assert "WHERE LEAID = '0200510' AND SY_STATUS_TEXT = 'Open' AND CHARTER_TEXT = 'Yes'" in validation[sql_field]
        assert "ORDER BY NCESSCH" in validation[sql_field]
        assert "LIMIT 10" in validation[sql_field]


def test_nces_ccd_lea_directory_facade_is_bounded_to_large_alaska_agencies() -> None:
    table = _table(_source(), "lea_directory")
    validation = table["validations"][0]

    assert table["ref"] == f"{NAMESPACE}.lea_directory"
    assert validation["id"] == table["ref"]
    assert validation["release"] == "x2024x25"
    assert validation["source_release"] == "2024-25"
    assert validation["compare"] == "exact"
    assert validation["order_by"] == ["LEAID"]
    assert validation["limit"] == 10
    assert f"read_csv_auto('{LEA_URL}', header = true, all_varchar = true)" in validation["direct_sql"]
    assert f"FROM {table['ref']}" in validation["odd_sql"]
    for sql_field in ("direct_sql", "odd_sql"):
        assert "SELECT LEAID, LEA_NAME, LCITY, ST, LEA_TYPE_TEXT, GSLO, GSHI, OPERATIONAL_SCHOOLS" in validation[sql_field]
        assert "WHERE ST = 'AK' AND SY_STATUS_TEXT = 'Open' AND TRY_CAST(OPERATIONAL_SCHOOLS AS INTEGER) >= 30" in validation[sql_field]
        assert "ORDER BY LEAID" in validation[sql_field]


def test_nces_ccd_discovery_exposes_both_zip_members_as_text_csv() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]

    assert discover_sql.count("'read_csv_auto' AS reader") == 2
    assert discover_sql.count(f"'{READER_OPTIONS}' AS reader_options") == 2
    assert f"'{SCHOOL_URL}' AS path" in discover_sql
    assert f"'{LEA_URL}' AS path" in discover_sql
    assert "'school_directory' AS name" in discover_sql
    assert "'lea_directory' AS name" in discover_sql
    assert discover_sql.count(";") == 1


def test_nces_ccd_columns_hint_uses_published_uppercase_header_names() -> None:
    """The source-contract canary compares columns_hint keys against the live
    schema, so every hinted column must be a real CCD directory header token."""
    source = _source()

    school_hints = _table(source, "school_directory")["columns_hint"]
    for column in ["SCHOOL_YEAR", "NCESSCH", "LEAID", "ST_SCHID", "ST_LEAID", "FIPST", "ST", "STATENAME", "SCH_NAME", "LEA_NAME", "LCITY", "LZIP", "SY_STATUS_TEXT", "SCH_TYPE_TEXT", "CHARTER_TEXT", "CHARTAUTH1", "G_PK_OFFERED", "GSLO", "GSHI", "LEVEL", "IGOFFERED"]:
        assert column in school_hints

    lea_hints = _table(source, "lea_directory")["columns_hint"]
    for column in ["SCHOOL_YEAR", "LEAID", "ST_LEAID", "LEA_NAME", "FIPST", "ST", "UNION", "LCITY", "SY_STATUS_TEXT", "LEA_TYPE_TEXT", "CHARTER_LEA_TEXT", "GSLO", "GSHI", "LEVEL", "OPERATIONAL_SCHOOLS"]:
        assert column in lea_hints

    for hints in (school_hints, lea_hints):
        assert all(column == column.upper() for column in hints)

    school_warnings = "\n".join(_table(source, "school_directory")["warnings"]).casefold()
    assert "leading zeros" in school_warnings
    assert "sy_status_text = 'open'" in school_warnings
    assert "102,178" in school_warnings
    assert "_1a_073025" in school_warnings
    lea_warnings = "\n".join(_table(source, "lea_directory")["warnings"]).casefold()
    assert "try_cast" in lea_warnings
    assert "19,630" in lea_warnings
