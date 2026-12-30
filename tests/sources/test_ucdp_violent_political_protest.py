from __future__ import annotations

import json
import re
from pathlib import Path

import duckdb

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "ucdp.violent-political-protest"
NAMESPACE = "odd.ucdp_vpp.x26_1"
EVENTS_URL = "https://ucdp.uu.se/downloads/vpp/GEDEvent_v26_1_4_1101_2512.csv"
DYADS_URL = "https://ucdp.uu.se/downloads/vpp/UCDP_VPP_Dataset_v26_1.xlsx"
READ_XLSX = f"read_xlsx('{DYADS_URL}', all_varchar = true)"
DYAD_FIXTURE = {
    "Dyad": "Government of Kyrgyzstan - Opponents of  Bakijev",
    "Dyad ID": "1",
    "Side A": "Government of Kyrgyzstan",
    "Side A ID": "2",
    "Side B": "Opponents of  Bakijev",
    "Side B ID": "3",
    "Location": "Kyrgyzstan",
    "GWNOLoc": "703",
    "Region ID": "3",
    "Region": "Asia",
    "Incompatibility": "Terrority",
    "Year": "2010",
    "Intensity": "1",
    "Outcome": "Demands fulfilled",
    "Version": "Version 26.1",
}
BLOCKED_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
    "getvariable", "current_setting", "duckdb_settings", "duckdb_secrets",
}


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _tables() -> dict[str, dict]:
    return {table["id"]: table for table in _source()["tables"]}


def _discovery_rows() -> dict[str, tuple]:
    discover_sql = _source()["discovery"]["discover_sql"]
    rows = duckdb.connect().execute(discover_sql.rstrip().rstrip(";")).fetchall()
    return {row[0]: row for row in rows}


def test_ucdp_vpp_is_a_pinned_cc_by_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["license_url"] == "https://creativecommons.org/licenses/by/4.0/"
    for part in ("version 26.1", "26.1.4.1101.2512", "Svensson", "Davies", "Changes:"):
        assert part in source["attribution"]
    assert source["requirements"] == {"duckdb_extensions": ["httpfs", "excel"]}
    assert source["release"]["latest"]["url"] == DYADS_URL
    assert source["discovery"]["namespace"] == NAMESPACE
    # Range reads of the workbook do not finish in a useful time.
    assert source["discovery"]["force_download"] is True
    assert list(_tables()) == ["events", "dyad_years"]


def test_ucdp_vpp_discovery_is_safe_and_pins_every_event_column() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]
    assert not set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower())) & BLOCKED_TOKENS
    assert discover_sql.count(";") == 1

    rows = _discovery_rows()
    assert set(rows) == {"events", "dyad_years"}
    _, reader, path, layer, raw_options = rows["events"]
    assert (reader, path, layer) == ("read_csv", EVENTS_URL, None)
    columns = json.loads(raw_options)["columns"]
    assert len(columns) == 49
    assert list(_tables()["events"]["columns_hint"]) == list(columns)
    assert (columns["best"], columns["date_start"]) == ("BIGINT", "TIMESTAMP")
    # gwnob is empty on every row, so the sniffer has nothing to type it from.
    assert columns["gwnob"] == "VARCHAR"

    assert rows["dyad_years"][1] == "sql"
    assert rows["dyad_years"][2].count(READ_XLSX) == 1


def test_ucdp_vpp_dyad_years_facade_types_codes_and_fixes_published_typos() -> None:
    cells = ", ".join(f"'{value}' AS \"{column}\"" for column, value in DYAD_FIXTURE.items())
    relation = duckdb.connect().sql(_discovery_rows()["dyad_years"][2].replace(READ_XLSX, f"(SELECT {cells})"))

    assert relation.columns == list(_tables()["dyad_years"]["columns_hint"])
    integers = {"dyad_id", "side_a_id", "side_b_id", "gwno_loc", "region_id", "year", "intensity"}
    for column, column_type in zip(relation.columns, relation.types):
        assert str(column_type) == ("BIGINT" if column in integers else "VARCHAR"), column
    assert relation.project("dyad_name, side_b, incompatibility, year").fetchall() == [
        ("Government of Kyrgyzstan - Opponents of Bakijev", "Opponents of Bakijev", "Territory", 2010)
    ]


def test_ucdp_vpp_validation_pairs_read_the_same_files_as_the_facade() -> None:
    for table_id, table in _tables().items():
        [validation] = table["validations"]
        direct, odd = validation["direct_sql"], validation["odd_sql"]

        assert table["ref"] == f"{NAMESPACE}.{table_id}"
        assert validation["id"] == table["ref"]
        assert validation["compare"] == "exact"
        assert f"FROM {table['ref']}\n" in odd
        for sql in (direct, odd):
            assert f"ORDER BY {', '.join(validation['order_by'])}\nLIMIT {validation['limit']};" in sql

    events = _tables()["events"]["validations"][0]["direct_sql"]
    assert f"'{EVENTS_URL}'" in events
    for column, column_type in json.loads(_discovery_rows()["events"][4])["columns"].items():
        assert f"'{column}': '{column_type}'" in events
    dyads = _tables()["dyad_years"]["validations"][0]["direct_sql"]
    assert READ_XLSX in dyads
    assert "SET force_download = true;" in dyads


def test_ucdp_vpp_warnings_cover_the_traps() -> None:
    traps = {
        "events": (
            "never add them", "not all protests", "AND year = year", "active_year = FALSE", "West Bank",
            "best = 0", "where_prec above 3", "2011",
        ),
        "dyad_years": (
            "at least 25 deaths", "no death count", "distinct dyad_id", "Not applicable", "12 months",
            "AND year = year", "Terrority",
        ),
    }
    for table_id, table in _tables().items():
        warnings = "\n".join(table["warnings"])
        for trap in traps[table_id]:
            assert trap in warnings
