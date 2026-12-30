from __future__ import annotations

import datetime
import re
from pathlib import Path

import duckdb

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "ons.pnbp.balance-of-payments"
NAMESPACE = "odd.ons_bop.latest"
TABLE_ID = "balance_of_payments"
REF = f"{NAMESPACE}.{TABLE_ID}"
URL = "https://www.ons.gov.uk/file?uri=/economy/nationalaccounts/balanceofpayments/datasets/balanceofpayments/current/pnbp.csv"
READER_CALL = f"read_csv('{URL}', header = false, all_varchar = true, sample_size = -1, names = ['label'])"
COLUMNS = ["cdid", "title", "unit", "release_date", "period", "period_type", "period_start", "value"]
TYPES = ["VARCHAR", "VARCHAR", "VARCHAR", "DATE", "VARCHAR", "VARCHAR", "DATE", "DOUBLE"]
BLOCKED_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
    "getvariable", "current_setting", "duckdb_settings", "duckdb_secrets",
}

# A miniature pnbp.csv: column 0 holds row labels, rows 1-7 are metadata, rows 8+
# are periods, one column per series. The % of GDP series publishes no unit.
MINI_CSV = (
    '"Title","BoP: current account balance as per cent of GDP","BoP Current Account Balance SA £m"\n'
    '"CDID","AA6H","HBOP"\n'
    '"PreUnit","","£"\n'
    '"Unit","","m"\n'
    '"Release Date","22-12-2026","22-12-2026"\n'
    '"Next release","25 March 2027","25 March 2027"\n'
    '"Important Notes","",""\n'
    '"1946","","-101"\n'
    '"2025","-3.5","-107298"\n'
    '"2026 Q3","-1.8","-14013"\n'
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


def test_ons_pnbp_is_an_ogl_httpfs_csv_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["categories"][0] == "trade"
    assert source["license_url"] == "https://www.nationalarchives.gov.uk/doc/open-government-licence/version/3/"
    assert "Open Government Licence v3.0" in source["attribution"]
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["discovery"]["namespace"] == NAMESPACE
    assert source["release"]["latest"]["method"] == "static-quarterly-regenerated-csv"


def test_ons_pnbp_discovery_is_safe_source_controlled_sql() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]

    assert not set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower())) & BLOCKED_TOKENS
    assert discover_sql.count(";") == 1

    name, reader, path = _discovery_row()
    assert name == TABLE_ID
    assert reader == "sql"
    assert ";" not in path
    assert not set(re.findall(r"[A-Za-z0-9_]+", path.lower())) & BLOCKED_TOKENS
    assert READER_CALL in path
    assert len(duckdb.extract_statements(path)) == 1


def test_ons_pnbp_reader_unpivots_and_parses_periods(tmp_path: Path) -> None:
    csv = tmp_path / "pnbp.csv"
    csv.write_text(MINI_CSV, encoding="utf-8")
    # Read a local copy through the same reader; httpfs is not needed offline.
    sql = _discovery_row()[2].replace(URL, str(csv))
    con = duckdb.connect()

    described = con.execute(f"DESCRIBE {sql}").fetchall()
    assert [(d[0], d[1]) for d in described] == list(zip(COLUMNS, TYPES))

    release = datetime.date(2026, 12, 22)
    gdp = "BoP: current account balance as per cent of GDP"
    gbp = "BoP Current Account Balance SA £m"
    # The empty 1946 cell of AA6H is dropped and its blank unit becomes NULL.
    assert con.execute(f"SELECT * FROM ({sql}) ORDER BY cdid, period_start").fetchall() == [
        ("AA6H", gdp, None, release, "2025", "year", datetime.date(2025, 1, 1), -3.5),
        ("AA6H", gdp, None, release, "2026 Q3", "quarter", datetime.date(2026, 7, 1), -1.8),
        ("HBOP", gbp, "m", release, "1946", "year", datetime.date(1946, 1, 1), -101.0),
        ("HBOP", gbp, "m", release, "2025", "year", datetime.date(2025, 1, 1), -107298.0),
        ("HBOP", gbp, "m", release, "2026 Q3", "quarter", datetime.date(2026, 7, 1), -14013.0),
    ]


def test_ons_pnbp_table_has_matching_validation_pair() -> None:
    table = _table()

    assert table["ref"] == REF
    assert list(table["columns_hint"]) == COLUMNS
    assert table["rows_basis"] == "full"

    (validation,) = table["validations"]
    assert validation["id"] == REF
    assert validation["source_release_floats"] is True
    assert validation["compare"] == "exact"
    assert f"FROM {REF}\n" in validation["odd_sql"]
    assert URL in validation["direct_sql"]
    for cdid in ("HBOP", "IKBJ"):
        assert cdid in validation["direct_sql"]
        assert cdid in validation["odd_sql"]


def test_ons_pnbp_warnings_cover_units_signs_and_misleading_titles() -> None:
    table = _table()
    warnings = "\n".join(table["warnings"])

    assert "NULL does not mean per cent" in table["columns_hint"]["unit"]
    assert "period_type" in warnings
    assert "HBNT (net) = HBNR (assets) + HBNS (liabilities)" in warnings
    assert "only compensation of employees" in warnings
    assert "HHZX" in warnings
    assert "in place" in warnings
    assert "hmrc_uktradeinfo.ots" in warnings
