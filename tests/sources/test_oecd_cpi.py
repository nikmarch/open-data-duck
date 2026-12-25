from __future__ import annotations

import json
from pathlib import Path

import duckdb

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "oecd.cpi"
NAMESPACE = "odd.oecd.latest"
TABLE_REF = f"{NAMESPACE}.cpi_all"
URL = (
    "https://sdmx.oecd.org/public/rest/data/OECD.SDD.TPS,DSD_PRICES@DF_PRICES_ALL,1.0/"
    ".M+Q.N.CPI.PA._T.N.GY?startPeriod=2015-01&format=csvfile"
)
HEADER = (
    "DATAFLOW,REF_AREA,FREQ,METHODOLOGY,MEASURE,UNIT_MEASURE,EXPENDITURE,ADJUSTMENT,TRANSFORMATION,"
    "TIME_PERIOD,OBS_VALUE,OBS_STATUS,UNIT_MULT,BASE_PER,DURABILITY,DECIMALS"
)


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _discovered() -> tuple:
    (row,) = duckdb.connect().execute(_source()["discovery"]["discover_sql"]).fetchall()
    return row


def test_oecd_cpi_declares_one_keyed_table() -> None:
    source = _source()
    assert source["status"] == "candidate"
    assert source["license_url"] == "https://www.oecd.org/en/about/terms-conditions.html"
    assert source["attribution"].startswith("OECD (<year>), Consumer price indices (CPIs, HICPs), COICOP 1999")
    assert source["release"]["latest"]["url"] == URL
    assert [table["ref"] for table in source["tables"]] == [TABLE_REF]

    name, reader, path, layer, _ = _discovered()
    assert (name, reader, path, layer) == ("cpi_all", "read_csv", URL, None)


def test_oecd_cpi_reader_options_fit_the_sdmx_csv(tmp_path: Path) -> None:
    flow = "OECD.SDD.TPS:DSD_PRICES@DF_PRICES_ALL(1.0)"
    sample = tmp_path / "cpi.csv"
    sample.write_text(
        f"{HEADER}\r\n"
        f"{flow},POL,M,N,CPI,PA,_T,N,GY,2016-11,0,A,,,,2\r\n"
        f"{flow},NZL,Q,N,CPI,PA,_T,N,GY,2022-Q2,7.3,A,,,,2\r\n",
        newline="",
    )
    options = json.loads(_discovered()[4])
    assert list(options["columns"]) == HEADER.split(",")
    assert list(_source()["tables"][0]["columns_hint"]) == HEADER.split(",")

    relation = duckdb.connect().read_csv(str(sample), header=options["header"], columns=options["columns"])
    rows = relation.project("REF_AREA, TIME_PERIOD, OBS_VALUE, UNIT_MULT, DECIMALS").fetchall()
    assert rows == [("POL", "2016-11", 0.0, None, 2), ("NZL", "2022-Q2", 7.3, None, 2)]


def test_oecd_cpi_validation_pair_compares_the_same_rows() -> None:
    (validation,) = _source()["tables"][0]["validations"]
    assert validation["id"] == TABLE_REF
    assert validation["compare"] == "exact"
    assert f"read_csv('{URL}'" in validation["direct_sql"]
    assert f"FROM {TABLE_REF}\n" in validation["odd_sql"]
    assert validation["direct_sql"].split("WHERE")[1] == validation["odd_sql"].split("WHERE")[1]


def test_every_oecd_cpi_table_carries_the_licence_conditions() -> None:
    """The licence was accepted on condition that each table has both warnings."""
    for table in _source()["tables"]:
        warnings = "\n".join(table["warnings"])
        assert "third-party restrictions" in warnings
        assert "60 downloads per hour" in warnings


def test_oecd_cpi_warns_about_misleading_series() -> None:
    warnings = "\n".join(_source()["tables"][0]["warnings"])
    assert "GBR is CPIH" in warnings
    assert "DSD_PRICES_COICOP2018@DF_PRICES_C2018_ALL" in warnings
    assert "Always filter FREQ" in warnings
