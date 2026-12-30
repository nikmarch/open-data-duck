from __future__ import annotations

import json
import re
from pathlib import Path

import duckdb
import pytest

from odd.registry import load_registry


NAMESPACE = "odd.eurostat_nrg.latest"
API = "https://ec.europa.eu/eurostat/api/dissemination/sdmx/2.1/data"
TABLES = {
    "household_electricity_prices": ("nrg_pc_204", "E7000"),
    "nonhousehold_electricity_prices": ("nrg_pc_205", "E7000"),
    "household_gas_prices": ("nrg_pc_202", "G3000"),
    "nonhousehold_gas_prices": ("nrg_pc_203", "G3000"),
}
# Eurostat licenses commercial reuse only for EU, EFTA and official candidate countries.
EU = set("AT BE BG CY CZ DE DK EE EL ES FI FR HR HU IE IT LT LU LV MT NL PL PT RO SE SI SK".split())
EFTA = {"CH", "IS", "LI", "NO"}
CANDIDATES = {"AL", "BA", "GE", "MD", "ME", "MK", "RS", "TR", "UA"}
AGGREGATES = {"EA", "EU27_2020"}
LICENSED = EU | EFTA | CANDIDATES | AGGREGATES


def _source() -> dict:
    registry = load_registry(Path("registry/sources.yml"))
    return next(source for source in registry["sources"] if source["id"] == "eurostat.nrg.energy-prices")


def _tables() -> dict[str, dict]:
    return {table["id"]: table for table in _source()["tables"]}


def _reader_sql() -> dict[str, str]:
    rows = duckdb.connect().execute(_source()["discovery"]["discover_sql"]).fetchall()
    assert all(row[1] == "sql" for row in rows)
    return {row[0]: row[2] for row in rows}


def _reader_call(sql: str) -> tuple[str, str, dict]:
    match = re.search(r"open_data_api_query\(\s*'([^']+)',\s*'([^']+)'\)", sql)
    assert match
    return match.group(0), match.group(1), json.loads(match.group(2))["api"]


def test_each_table_reads_its_own_dataset_with_filters_in_the_key() -> None:
    readers = _reader_sql()
    assert list(readers) == list(_tables()) == list(TABLES)
    for table_id, (code, siec) in TABLES.items():
        _, url, api = _reader_call(readers[table_id])
        # The key order of all four datasets is freq.siec.nrg_cons.unit.tax.currency.geo.
        assert url == (
            f"{API}/{code}/S.{siec}.{{nrg_cons}}.{{unit}}.{{tax}}.{{currency}}.{{geo}}"
            "?startPeriod={time_period:min}&endPeriod={time_period:max}&format=SDMX-CSV"
        )
        assert api["dialect"] == "sdmx"
        assert set(api["filters"]) == {"nrg_cons", "unit", "tax", "currency", "geo", "time_period"}
        assert [name for name, _ in api["columns"]] == list(_tables()[table_id]["columns_hint"])


@pytest.mark.parametrize("table_id", TABLES)
def test_reader_returns_only_countries_the_license_covers(table_id: str) -> None:
    sql = _reader_sql()[table_id]
    call, _, _ = _reader_call(sql)
    # UK and XK are in the data; the rest catch partial matches and new codes.
    codes = LICENSED | {"UK", "XK", "US", "EA20", "EU27_2020_EFTA", "XDE", "DEX", ""}
    values = ", ".join(f"('{code}')" for code in sorted(codes))
    offline = sql.replace(call, f"(VALUES {values}, (NULL)) AS data(geo)")
    assert {row[0] for row in duckdb.connect().execute(offline).fetchall()} == LICENSED


def test_warnings_name_the_countries_left_out() -> None:
    for table_id, table in _tables().items():
        [license_warning] = [text for text in table["warnings"] if text.startswith("License:")]
        assert "United Kingdom (UK)" in license_warning
        # The gas datasets have no Kosovo rows.
        assert ("Kosovo (XK)" in license_warning) == ("electricity" in table_id)


def test_validation_pairs_select_the_same_rows() -> None:
    for table_id, table in _tables().items():
        [validation] = table["validations"]
        code, siec = TABLES[table_id]
        match = re.search(rf"{API}/{code}/S\.{siec}\.([^.]+)\.KWH\.([^.]+)\.EUR\.DE\+ES\+EU27_2020\+FR\?", validation["direct_sql"])
        assert match
        band, tax = match.groups()
        assert validation["id"] == f"{NAMESPACE}.{table_id}"
        assert f"FROM {NAMESPACE}.{table_id}\n" in validation["odd_sql"]
        assert f"nrg_cons = '{band}'" in validation["odd_sql"]
        assert f"tax = '{tax}'" in validation["odd_sql"]
        # Gas prices come per kWh and per GJ, so gas queries must fix the unit.
        assert ("unit = 'KWH'" in validation["odd_sql"]) == ("gas" in table_id)


def test_table_names_are_unique_in_the_shared_namespace() -> None:
    registry = load_registry(Path("registry/sources.yml"))
    refs = [
        table["ref"]
        for source in registry["sources"]
        if source.get("discovery", {}).get("namespace") == NAMESPACE
        for table in source["tables"]
    ]
    assert len(refs) == len(set(refs)) == 6
