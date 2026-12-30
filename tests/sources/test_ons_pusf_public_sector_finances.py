from __future__ import annotations

import datetime
import re
from pathlib import Path

import duckdb

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "ons.pusf.public-sector-finances"
NAMESPACE = "odd.ons_pusf.latest"
TABLE_ID = "public_sector_finances"
REF = f"{NAMESPACE}.{TABLE_ID}"
URL = "https://www.ons.gov.uk/file?uri=/economy/governmentpublicsectorandtaxes/publicsectorfinance/datasets/publicsectorfinances/current/pusf.csv"
READER_CALL = f"read_csv('{URL}', header = false, all_varchar = true, sample_size = -1, names = ['label'])"
COLUMNS = ["cdid", "title", "unit", "release_date", "period", "period_type", "period_start", "value"]
TYPES = ["VARCHAR", "VARCHAR", "VARCHAR", "DATE", "VARCHAR", "VARCHAR", "DATE", "DOUBLE"]
BLOCKED_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
    "getvariable", "current_setting", "duckdb_settings", "duckdb_secrets",
}

# A miniature pusf.csv: column 0 holds row labels, rows 1-7 are metadata, rows 8+ are
# periods (years, quarters, months in one list), one column per series. Like the real
# file it has a blank Unit (A3PT) and swapped Unit/PreUnit cells (GTAO).
MINI_CSV = (
    '"Title","PS: Net Borrowing (excluding public sector banks): £m: CPNSA",'
    '"PS: Net Debt (excluding public sector banks): £bn: CPNSA",'
    '"General Government Net Borrowing as a %GDP: CPNSA",'
    '"CG: Current receipts: Taxes on production: Tobacco: £m CPNSA"\n'
    '"CDID","J5II","HF6W","A3PT","GTAO"\n'
    '"PreUnit","£","£","","m"\n'
    '"Unit","m","bn","","£"\n'
    '"Release Date","22-12-2026","22-12-2026","22-12-2026","22-12-2026"\n'
    '"Next release","22 January 2027","22 January 2027","22 January 2027","22 January 2027"\n'
    '"Important Notes","","","",""\n'
    '"1938","","","",""\n'
    '"2025","-150777","2923.8","5.3",""\n'
    '"2026 Q3","-37716","3004.5","",""\n'
    '"2026 SEP","-22132","3004.5","",""\n'
    '"2026 NOV","-8675","3063.5","","612"\n'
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


def test_ons_pusf_is_an_ogl_httpfs_csv_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["categories"] == ["finance-fiscal"]
    assert source["authority"].startswith("Office for National Statistics (ONS), United Kingdom")
    assert source["license_url"] == "https://www.nationalarchives.gov.uk/doc/open-government-licence/version/3/"
    assert "Open Government Licence v3.0" in source["attribution"]
    assert "unpivots" in source["attribution"]
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["discovery"]["namespace"] == NAMESPACE
    assert source["release"]["latest"]["method"] == "static-monthly-regenerated-csv"
    assert _table()["id"] == TABLE_ID


def test_ons_pusf_discovery_is_safe_source_controlled_sql() -> None:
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


def test_ons_pusf_reader_unpivots_and_parses_periods(tmp_path: Path) -> None:
    csv = tmp_path / "pusf.csv"
    csv.write_text(MINI_CSV, encoding="utf-8")
    path = _discovery_row()[2]
    # Read a local copy through the same reader; httpfs is not needed offline.
    sql = path.replace(URL, str(csv))
    con = duckdb.connect()

    described = con.execute(f"DESCRIBE {sql}").fetchall()
    assert [(d[0], d[1]) for d in described] == list(zip(COLUMNS, TYPES))

    release = datetime.date(2026, 12, 22)
    borrowing = "PS: Net Borrowing (excluding public sector banks): £m: CPNSA"
    debt = "PS: Net Debt (excluding public sector banks): £bn: CPNSA"
    gg = "General Government Net Borrowing as a %GDP: CPNSA"
    tobacco = "CG: Current receipts: Taxes on production: Tobacco: £m CPNSA"
    rows = con.execute(f"SELECT * FROM ({sql}) ORDER BY cdid, period_type, period_start").fetchall()
    assert rows == [
        # Blank Unit and blank PreUnit -> NULL unit.
        ("A3PT", gg, None, release, "2025", "year", datetime.date(2025, 1, 1), 5.3),
        # Swapped Unit/PreUnit cells stay as published; a table warning covers them.
        ("GTAO", tobacco, "£", release, "2026 NOV", "month", datetime.date(2026, 11, 1), 612.0),
        ("HF6W", debt, "bn", release, "2026 SEP", "month", datetime.date(2026, 9, 1), 3004.5),
        ("HF6W", debt, "bn", release, "2026 NOV", "month", datetime.date(2026, 11, 1), 3063.5),
        ("HF6W", debt, "bn", release, "2026 Q3", "quarter", datetime.date(2026, 7, 1), 3004.5),
        ("HF6W", debt, "bn", release, "2025", "year", datetime.date(2025, 1, 1), 2923.8),
        ("J5II", borrowing, "m", release, "2026 SEP", "month", datetime.date(2026, 9, 1), -22132.0),
        ("J5II", borrowing, "m", release, "2026 NOV", "month", datetime.date(2026, 11, 1), -8675.0),
        ("J5II", borrowing, "m", release, "2026 Q3", "quarter", datetime.date(2026, 7, 1), -37716.0),
        ("J5II", borrowing, "m", release, "2025", "year", datetime.date(2025, 1, 1), -150777.0),
    ]
    # Metadata rows never leak into observations and empty cells are dropped, not NULL.
    assert con.execute(f"SELECT count(*) FROM ({sql}) WHERE period_start IS NULL OR value IS NULL").fetchone() == (0,)


def test_ons_pusf_table_has_matching_validation_pair() -> None:
    table = _table()

    assert table["ref"] == REF
    assert list(table["columns_hint"]) == COLUMNS
    assert table["rows_basis"] == "full"
    assert table["rows_estimate"] > 0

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
    for cdid in ("J5II", "HF6W"):
        assert cdid in validation["direct_sql"]
        assert cdid in validation["odd_sql"]


def test_ons_pusf_warnings_cover_sign_units_financial_years_and_text_periods() -> None:
    table = _table()
    warnings = "\n".join(table["warnings"])

    assert "downloads the whole" in warnings
    assert "Always filter period_type" in warnings
    assert "sign convention" in warnings
    assert "calendar years" in warnings
    assert "J5IJ" in warnings and "financial year ending that March" in warnings
    assert "GTAO" in warnings and "£ million" in warnings
    assert "max(period)" in warnings
    assert "in place" in warnings
    assert any("frequency" in item for item in table["ask_for"])
    assert any("public sector banks" in item for item in table["ask_for"])
