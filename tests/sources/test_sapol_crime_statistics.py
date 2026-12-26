from __future__ import annotations

import datetime
import json
import re
from pathlib import Path

import duckdb
import pytest

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "sapol.crime_statistics"
NAMESPACE = "odd.sapol.latest"
PACKAGE_URL = "https://data.sa.gov.au/data/api/3/action/package_show?id=860126f7-eeb5-4fbc-be44-069aa0467d11"
BLOCKED_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
    "getvariable", "current_setting", "duckdb_settings", "duckdb_secrets",
}  # fmt: skip
DAILY = "reported_offences_by_suburb_daily"
ABUSE = "family_domestic_abuse_offences"
COLUMN_TYPES = {
    DAILY: {
        "financial_year": "VARCHAR",
        "reported_date": "DATE",
        "suburb": "VARCHAR",
        "postcode": "VARCHAR",
        "offence_level_1": "VARCHAR",
        "offence_level_2": "VARCHAR",
        "offence_level_3": "VARCHAR",
        "offence_count": "BIGINT",
    },
    ABUSE: {
        "financial_year": "VARCHAR",
        "financial_quarter": "INTEGER",
        "quarter_start": "DATE",
        "postcode": "VARCHAR",
        "offence_level_1": "VARCHAR",
        "offence_level_2": "VARCHAR",
        "offence_level_3": "VARCHAR",
        "offence_count": "BIGINT",
    },
}
LEVELS = "Postcode - Incident,Offence Level 1 Description,Offence Level 2 Description,Offence Level 3 Description"
DAILY_HEADER = f"Reported Date,Suburb - Incident,{LEVELS},Offence count\n"
ABUSE_HEADER = f"Financial Quarter And Year Name - Reported,{LEVELS},Offence Count\n"
PERSON = "OFFENCES AGAINST THE PERSON"
PROPERTY = "OFFENCES AGAINST PROPERTY"


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _tables() -> dict[str, dict]:
    return {table["id"]: table for table in _source()["tables"]}


def _discover(tmp_path: Path, resources: list[tuple[str, str]]) -> dict[str, str]:
    """Run discover_sql against a local CKAN response and return the SQL per table."""
    package = tmp_path / "package.json"
    listed = [{"name": name, "url": url, "format": "CSV"} for name, url in resources]
    package.write_text(json.dumps({"success": True, "result": {"metadata_modified": "2026-11-19T00:23:41", "resources": listed}}))
    discover_sql = _source()["discovery"]["discover_sql"]
    assert PACKAGE_URL in discover_sql
    sql = discover_sql.replace(PACKAGE_URL, str(package)).rstrip().rstrip(";")
    rows = duckdb.connect().execute(sql).fetchall()
    assert [row[1] for row in rows] == ["sql", "sql"]
    return {row[0]: row[2] for row in rows}


@pytest.fixture
def resources(tmp_path: Path) -> list[tuple[str, str]]:
    files = {
        "2019-20-data_sa_crime.csv": DAILY_HEADER
        + f"1/07/2019,ADELAIDE,870,{PROPERTY},THEFT AND RELATED OFFENCES,Other theft,2\n"
        + f'31/12/2019,NOT DISCLOSED,NOT DISCLOSED,{PROPERTY},FRAUD DECEPTION AND RELATED OFFENCES,"Other fraud, deception and related offences",1\n'
        + ",,,,,,\n",
        "data_sa_crime_q1_2026-27.csv": DAILY_HEADER + f"01/07/2026,,,{PERSON},ASSAULT,Common Assault,3\n",
        "2019-20-fda.csv": ABUSE_HEADER + f"Q1-2019/2020,872,{PERSON},ASSAULT,Common Assault,4\n,,,,,\n",
        "2022-2023-jul-to-jun-fda.csv": ABUSE_HEADER + f'"Q3-2022/2023","5290","{PERSON}","ASSAULT","Common Assault","5"\n',
    }
    for name, text in files.items():
        (tmp_path / name).write_text(text)
    return [
        ("Crime Statistics 2026-27 Q1", str(tmp_path / "data_sa_crime_q1_2026-27.csv")),
        ("Crime statistics 2019-20", str(tmp_path / "2019-20-data_sa_crime.csv")),
        ("Family & Domestic Abuse related-offences 2022-23", str(tmp_path / "2022-2023-jul-to-jun-fda.csv")),
        ("Family & Domestic Abuse-related offences 2019-20", str(tmp_path / "2019-20-fda.csv")),
    ]


def test_sapol_is_a_cc_by_state_source() -> None:
    source = _source()
    assert source["status"] == "candidate"
    assert source["categories"] == ["crime-justice"]
    assert source["geography"] == [{"level": "state", "code": "AU-SA"}]
    assert source["license_url"] == "https://creativecommons.org/licenses/by/4.0/"
    assert "CC BY 4.0" in source["attribution"]
    assert "Changes:" in source["attribution"]
    assert source["requirements"] == {"duckdb_extensions": ["httpfs", "excel"]}
    assert source["release"]["latest"]["url"] == PACKAGE_URL
    assert source["discovery"]["namespace"] == NAMESPACE


def test_sapol_source_sql_passes_the_native_blocklist(tmp_path: Path, resources: list[tuple[str, str]]) -> None:
    source = _source()
    statements = [source["discovery"]["discover_sql"], source["release"]["latest"]["resolve_sql"]]
    for sql in [statement.rstrip().removesuffix(";") for statement in statements] + list(_discover(tmp_path, resources).values()):
        assert ";" not in sql
        assert not set(re.findall(r"[A-Za-z0-9_]+", sql.lower())) & BLOCKED_TOKENS


def test_sapol_daily_reader_cleans_dates_postcodes_and_blank_rows(tmp_path: Path, resources: list[tuple[str, str]]) -> None:
    sql = _discover(tmp_path, resources)[DAILY]
    con = duckdb.connect()
    assert {row[0]: row[1] for row in con.execute(f"DESCRIBE {sql}").fetchall()} == COLUMN_TYPES[DAILY]
    rows = con.execute(f"SELECT * EXCLUDE (offence_level_1, offence_level_2) FROM ({sql}) ORDER BY reported_date").fetchall()
    assert rows == [
        ("2019-20", datetime.date(2019, 7, 1), "ADELAIDE", "0870", "Other theft", 2),
        ("2019-20", datetime.date(2019, 12, 31), "NOT DISCLOSED", "NOT DISCLOSED", "Other fraud, deception and related offences", 1),
        ("2026-27", datetime.date(2026, 7, 1), None, None, "Common Assault", 3),
    ]


def test_sapol_abuse_reader_splits_the_financial_quarter(tmp_path: Path, resources: list[tuple[str, str]]) -> None:
    sql = _discover(tmp_path, resources)[ABUSE]
    con = duckdb.connect()
    assert {row[0]: row[1] for row in con.execute(f"DESCRIBE {sql}").fetchall()} == COLUMN_TYPES[ABUSE]
    rows = con.execute(
        f"SELECT financial_year, financial_quarter, quarter_start, postcode, offence_count FROM ({sql}) ORDER BY quarter_start"
    ).fetchall()
    assert rows == [
        ("2019-20", 1, datetime.date(2019, 7, 1), "0872", 4),
        ("2022-23", 3, datetime.date(2023, 1, 1), "5290", 5),
    ]


def test_sapol_reads_xlsx_years_with_read_xlsx(tmp_path: Path, resources: list[tuple[str, str]]) -> None:
    assert "read_xlsx" not in _discover(tmp_path, resources)[DAILY]

    xlsx = "https://example.org/resource/x/download/2011-12-data_sa_crime.xlsx"
    sql = _discover(tmp_path, [*resources, ("Crime Statistics 2011-12", xlsx)])[DAILY]
    csv_part, xlsx_part = sql.split(" UNION ALL ")
    assert xlsx not in csv_part
    assert xlsx_part.startswith("SELECT '2011-12' AS financial_year, ")
    assert f"read_xlsx('{xlsx}', header = true, all_varchar = true)" in xlsx_part


def test_sapol_validation_pairs_and_hints() -> None:
    tables = _tables()
    assert list(tables) == [DAILY, ABUSE]
    for table_id, table in tables.items():
        ref = f"{NAMESPACE}.{table_id}"
        assert table["ref"] == ref
        assert list(table["columns_hint"]) == list(COLUMN_TYPES[table_id])
        [validation] = table["validations"]
        assert validation["id"] == ref
        assert validation["compare"] == "exact"
        assert validation["source_release_floats"] is True
        assert f"FROM {ref}\n" in validation["odd_sql"]
        assert "financial_year = '2025-26'" in validation["odd_sql"]
        assert "2025-26.csv" in validation["direct_sql"]


def test_sapol_warnings_cover_the_main_traps() -> None:
    for table in _tables().values():
        warnings = "\n".join(table["warnings"])
        assert "Never add the two together" in warnings
        assert "changed on 1 July 2025" in warnings
        assert "partial" in warnings
        assert "Aggregate before publishing" in warnings
    assert "Filter on financial_year" in "\n".join(_tables()[DAILY]["warnings"])
