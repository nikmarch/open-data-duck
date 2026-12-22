from __future__ import annotations

import datetime
import re
from pathlib import Path

import duckdb

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "ons.lms"
NAMESPACE = "odd.ons_lms.latest"
TABLE_ID = "labour_market"
REF = f"{NAMESPACE}.{TABLE_ID}"
URL = "https://www.ons.gov.uk/file?uri=/employmentandlabourmarket/peopleinwork/employmentandemployeetypes/datasets/labourmarketstatistics/current/lms.csv"
READER_CALL = f"read_csv('{URL}', header = false, all_varchar = true, sample_size = -1, names = ['label'])"
COLUMNS = ["cdid", "title", "unit", "release_date", "period", "period_type", "period_start", "value"]
TYPES = ["VARCHAR", "VARCHAR", "VARCHAR", "DATE", "VARCHAR", "VARCHAR", "DATE", "DOUBLE"]
BLOCKED_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
    "getvariable", "current_setting", "duckdb_settings", "duckdb_secrets",
}

# A miniature lms.csv: column 0 holds row labels, rows 1-7 are metadata, rows 8+ are
# periods (years, quarters, months in one list), one column per series. The real file
# has trailing newlines inside some Unit cells, a blank Unit for most series and a
# '£' PreUnit for the AWE level series; the miniature reproduces all three.
MINI_CSV = (
    '"Title","Unemployment rate (aged 16 and over, seasonally adjusted): %",'
    '"Number of People in Employment (aged 16 and over, seasonally adjusted):000s",'
    '"AWE: Whole Economy Level (£): Seasonally Adjusted Total Pay Excluding Arrears",'
    '"UK Vacancies (thousands) - Total"\n'
    '"CDID","MGSX","MGRZ","KAB9","AP2Y"\n'
    '"PreUnit","","","£",""\n'
    '"Unit","%","000s\n","",""\n'
    '"Release Date","15-12-2026","15-12-2026","15-12-2026","15-12-2026"\n'
    '"Next release","20 January 2027","20 January 2027","20 January 2027","20 January 2027"\n'
    '"Important Notes","","","",""\n'
    '"1891","","","",""\n'
    '"2025","4.6","34211","",""\n'
    '"2026","","","","712"\n'
    '"2026 Q3","4.8","34600","759",""\n'
    '"2026 AUG","4.6","34625","",""\n'
    '"2026 SEP","4.7","34592","761","695"\n'
)


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _table() -> dict:
    (table,) = _source()["tables"]
    return table


def _discovery_row() -> tuple:
    discover_sql = _source()["discovery"]["discover_sql"]
    (row,) = duckdb.connect().execute(discover_sql.rstrip().rstrip(";")).fetchall()
    return row


def test_ons_lms_is_an_ogl_httpfs_csv_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["authority"].startswith("Office for National Statistics (ONS), United Kingdom")
    assert source["license_url"] == "https://www.nationalarchives.gov.uk/doc/open-government-licence/version/3/"
    assert "Open Government Licence v3.0" in source["attribution"]
    assert "unpivots" in source["attribution"]
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["discovery"]["namespace"] == NAMESPACE
    assert source["release"]["latest"]["method"] == "static-monthly-regenerated-csv"
    assert _table()["id"] == TABLE_ID


def test_ons_lms_discovery_is_safe_source_controlled_sql() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]

    assert not set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower())) & BLOCKED_TOKENS
    assert discover_sql.count(";") == 1

    name, reader, path = _discovery_row()
    assert name == TABLE_ID
    assert reader == "sql"
    assert ";" not in path
    assert not set(re.findall(r"[A-Za-z0-9_]+", path.lower())) & BLOCKED_TOKENS
    assert READER_CALL in path
    assert "UNPIVOT" in path
    assert len(duckdb.extract_statements(path)) == 1


def test_ons_lms_reader_unpivots_trims_units_and_parses_periods(tmp_path: Path) -> None:
    csv = tmp_path / "lms.csv"
    csv.write_text(MINI_CSV, encoding="utf-8")
    path = _discovery_row()[2]
    # Read a local copy through the same reader; httpfs is not needed offline.
    sql = path.replace(URL, str(csv))
    con = duckdb.connect()

    described = con.execute(f"DESCRIBE {sql}").fetchall()
    assert [(d[0], d[1]) for d in described] == list(zip(COLUMNS, TYPES))

    release = datetime.date(2026, 12, 15)
    unemp = "Unemployment rate (aged 16 and over, seasonally adjusted): %"
    empl = "Number of People in Employment (aged 16 and over, seasonally adjusted):000s"
    awe = "AWE: Whole Economy Level (£): Seasonally Adjusted Total Pay Excluding Arrears"
    vac = "UK Vacancies (thousands) - Total"
    rows = con.execute(f"SELECT * FROM ({sql}) ORDER BY cdid, period_type, period_start").fetchall()
    assert rows == [
        # Vacancies: blank Unit and blank PreUnit -> NULL unit.
        ("AP2Y", vac, None, release, "2026 SEP", "month", datetime.date(2026, 9, 1), 695.0),
        ("AP2Y", vac, None, release, "2026", "year", datetime.date(2026, 1, 1), 712.0),
        # AWE level: blank Unit falls back to the '£' PreUnit.
        ("KAB9", awe, "£", release, "2026 SEP", "month", datetime.date(2026, 9, 1), 761.0),
        ("KAB9", awe, "£", release, "2026 Q3", "quarter", datetime.date(2026, 7, 1), 759.0),
        # Employment level: the trailing newline inside the Unit cell is trimmed.
        ("MGRZ", empl, "000s", release, "2026 AUG", "month", datetime.date(2026, 8, 1), 34625.0),
        ("MGRZ", empl, "000s", release, "2026 SEP", "month", datetime.date(2026, 9, 1), 34592.0),
        ("MGRZ", empl, "000s", release, "2026 Q3", "quarter", datetime.date(2026, 7, 1), 34600.0),
        ("MGRZ", empl, "000s", release, "2025", "year", datetime.date(2025, 1, 1), 34211.0),
        ("MGSX", unemp, "%", release, "2026 AUG", "month", datetime.date(2026, 8, 1), 4.6),
        ("MGSX", unemp, "%", release, "2026 SEP", "month", datetime.date(2026, 9, 1), 4.7),
        ("MGSX", unemp, "%", release, "2026 Q3", "quarter", datetime.date(2026, 7, 1), 4.8),
        ("MGSX", unemp, "%", release, "2025", "year", datetime.date(2025, 1, 1), 4.6),
    ]
    # Metadata rows never leak into observations and empty cells are dropped, not NULL.
    assert con.execute(f"SELECT count(*) FROM ({sql}) WHERE period_start IS NULL OR value IS NULL").fetchone() == (0,)


def test_ons_lms_table_has_matching_validation_pair() -> None:
    table = _table()

    assert table["ref"] == REF
    assert list(table["columns_hint"]) == COLUMNS
    assert table["rows_basis"] == "full"
    assert table["rows_estimate"] > 800_000

    (validation,) = table["validations"]
    assert validation["id"] == REF
    assert validation["release"] == "latest"
    assert validation["source_release_floats"] is True
    assert validation["compare"] == "exact"
    assert validation["order_by"] == ["cdid", "period"]
    assert validation["limit"] == 10
    assert f"FROM {REF}\n" in validation["odd_sql"]
    assert URL in validation["direct_sql"]
    assert "UNPIVOT" in validation["direct_sql"]
    for cdid in ("MGSX", "LF24", "LF2S", "MGRZ"):
        assert cdid in validation["direct_sql"]
        assert cdid in validation["odd_sql"]


def test_ons_lms_warnings_cover_scan_cost_rolling_quarters_and_lfs_quality() -> None:
    table = _table()
    warnings = "\n".join(table["warnings"])

    assert "downloads the whole" in warnings
    assert "period_type" in warnings
    assert "rolling three-month" in warnings
    assert "middle month" in warnings
    assert "LFS Experimental" in warnings
    assert "in place" in warnings
    assert "claimant" in warnings.lower()
    assert any("frequency" in item for item in table["ask_for"])
    assert any("SA" in item for item in table["ask_for"])
