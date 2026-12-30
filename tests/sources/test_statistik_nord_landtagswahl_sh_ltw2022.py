from __future__ import annotations

import re
from pathlib import Path

import duckdb

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "statistik_nord.landtagswahl-sh.ltw2022"
REF = "odd.statistik_nord.ltw2022.polling_district_results"
CSV_URL = "https://www.wahlen-sh.de/ltw_2022/ergebnis-download.csv"
# Party numbers from the publisher's field list (Feldbezeichnungen_Ltw_SH_2022.xlsx).
PARTIES = {
    1: "cdu", 2: "spd", 3: "gruene", 4: "fdp", 5: "afd", 6: "die_linke", 7: "ssw", 8: "piraten",
    9: "freie_waehler", 10: "die_partei", 11: "zentrum", 12: "diebasis", 13: "die_humanisten",
    14: "gesundheitsforschung", 15: "tierschutzpartei", 16: "volt", 17: "buendnis_c", 18: "familie",
    19: "lkr", 20: "independent",
}
LIST_NUMBERS = set(range(1, 17))
DIRECT_NUMBERS = set(PARTIES) - {8, 14, 15}


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _table() -> dict:
    (table,) = _source()["tables"]
    return table


def _facade_sql() -> str:
    ((name, reader, path),) = duckdb.connect().execute(_source()["discovery"]["discover_sql"]).fetchall()
    assert (name, reader) == ("polling_district_results", "sql")
    return path


def _renames() -> dict[str, str]:
    return dict(re.findall(r'"([^"]+)" AS (\w+)', _facade_sql()))


def test_license_geography_and_table() -> None:
    source = _source()
    assert source["status"] == "candidate"
    assert source["categories"] == ["elections"]
    assert source["geography"] == [{"level": "state", "code": "DE-SH"}]
    assert source["license_url"] == "https://www.govdata.de/dl-de/by-2-0"
    assert "Statistikamt Nord" in source["attribution"]
    assert "Namensnennung" in source["attribution"]
    assert _table()["ref"] == REF
    assert _table()["rows_estimate"] > 0


def test_facade_reads_the_csv_without_semicolons() -> None:
    path = _facade_sql()
    assert ";" not in path
    assert f"read_csv('{CSV_URL}', delim = chr(59)" in path
    for column in ("Wahlkreis", "Wahlbezirk Nr.", "Gemeinde/Amt Nr."):
        assert f"'{column}': 'VARCHAR'" in path


def test_party_columns_follow_the_publisher_field_list() -> None:
    renames = _renames()
    party_columns = {source: target for source, target in renames.items() if re.fullmatch(r"[DF]\d+", source)}
    expected = {f"D{number}": f"direct_{PARTIES[number]}" for number in DIRECT_NUMBERS}
    expected |= {f"F{number}": f"list_{PARTIES[number]}" for number in LIST_NUMBERS}
    assert party_columns == expected


def test_every_facade_column_has_a_typed_hint() -> None:
    hints = _table()["columns_hint"]
    assert list(hints) == list(_renames().values())
    assert {hint.split()[0] for hint in hints.values()} == {"VARCHAR", "BIGINT"}
    assert set(_table()["key_columns"]) <= set(hints)


def test_warnings_cover_votes_turnout_and_postal_districts() -> None:
    warnings = " ".join(_table()["warnings"])
    assert "Never add the two together" in warnings
    assert "Do not compute turnout per row" in warnings
    assert "sum(voters_postal_mixed_district)" in warnings
    assert "NULL means no candidate" in warnings


def test_validation_compares_all_constituencies() -> None:
    (validation,) = _table()["validations"]
    assert validation["id"] == REF
    assert validation["compare"] == "exact"
    assert CSV_URL in validation["direct_sql"]
    assert f"FROM {REF}\n" in validation["odd_sql"]
    assert "read_" not in validation["odd_sql"]
    for sql in (validation["direct_sql"], validation["odd_sql"]):
        assert "LIMIT 35;" in sql
