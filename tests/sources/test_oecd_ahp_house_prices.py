from __future__ import annotations

import json
from pathlib import Path

import duckdb

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "oecd.ahp.house-prices"
NAMESPACE = "odd.oecd_ahp.latest"
BASE_URL = (
    "https://sdmx.oecd.org/public/rest/data/"
    "OECD.ECO.MPD,DSD_AN_HOUSE_PRICES@DF_HOUSE_PRICES,1.0/"
)
URLS = {
    "house_price_indicators_quarterly": f"{BASE_URL}.Q..?format=csvfile",
    "house_price_indicators_annual": f"{BASE_URL}.A..?format=csvfile",
}
HEADER = (
    "DATAFLOW,REF_AREA,FREQ,MEASURE,UNIT_MEASURE,TIME_PERIOD,OBS_VALUE,OBS_STATUS,"
    "UNIT_MULT,ADJUSTMENT,DECIMALS,BASE_PER"
)
FLOW = "OECD.ECO.MPD:DSD_AN_HOUSE_PRICES@DF_HOUSE_PRICES(1.0)"


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _discovered() -> dict[str, tuple]:
    rows = duckdb.connect().execute(_source()["discovery"]["discover_sql"]).fetchall()
    return {row[0]: row[1:] for row in rows}


def _read(tmp_path: Path, table_id: str, *lines: str) -> list[tuple]:
    sample = tmp_path / f"{table_id}.csv"
    sample.write_text("\r\n".join([HEADER, *lines, ""]), newline="")
    options = json.loads(_discovered()[table_id][3])
    relation = duckdb.connect().read_csv(str(sample), header=options["header"], columns=options["columns"])
    return relation.project("REF_AREA, MEASURE, TIME_PERIOD, OBS_VALUE, BASE_PER").fetchall()


def test_oecd_ahp_declares_one_table_per_frequency() -> None:
    source = _source()
    assert source["status"] == "candidate"
    assert source["license_url"] == "https://www.oecd.org/en/about/terms-conditions.html"
    assert source["attribution"].startswith("OECD (<year>), Analytical house prices indicators")
    assert [table["ref"] for table in source["tables"]] == [f"{NAMESPACE}.{name}" for name in URLS]
    assert {name: row[:3] for name, row in _discovered().items()} == {
        name: ("read_csv", url, None) for name, url in URLS.items()
    }


def test_oecd_ahp_reader_options_fit_the_sdmx_csv(tmp_path: Path) -> None:
    for table in _source()["tables"]:
        options = json.loads(_discovered()[table["id"]][3])
        assert list(options["columns"]) == HEADER.split(",")
        assert list(table["columns_hint"]) == HEADER.split(",")

    # The ratios to the long-term average have no index base year.
    assert _read(
        tmp_path,
        "house_price_indicators_quarterly",
        f"{FLOW},USA,Q,RHP,IX,2025-Q1,154.668651657221,A,0,S,1,2015",
        f"{FLOW},USA,Q,HPI_YDH_AVG,PT_AVG_L_TERM,2025-Q1,113.2,A,0,S,1,",
    ) == [
        ("USA", "RHP", "2025-Q1", 154.668651657221, 2015),
        ("USA", "HPI_YDH_AVG", "2025-Q1", 113.2, None),
    ]
    assert _read(
        tmp_path,
        "house_price_indicators_annual",
        f"{FLOW},DEU,A,RHP,IX,2024,115.623418391829,A,0,S,1,2015",
    ) == [("DEU", "RHP", 2024, 115.623418391829, 2015)]


def test_oecd_ahp_validation_pairs_compare_the_same_rows() -> None:
    for table in _source()["tables"]:
        (validation,) = table["validations"]
        assert validation["id"] == table["ref"]
        assert f"read_csv('{URLS[table['id']]}'" in validation["direct_sql"]
        assert f"FROM {table['ref']}\n" in validation["odd_sql"]
        assert validation["direct_sql"].split("WHERE")[1] == validation["odd_sql"].split("WHERE")[1]


def test_every_oecd_ahp_table_carries_the_licence_conditions() -> None:
    """The licence was accepted on condition that each table has both warnings."""
    for table in _source()["tables"]:
        warnings = "\n".join(table["warnings"])
        assert "third-party restrictions" in warnings
        assert "60 downloads per hour" in warnings


def test_every_oecd_ahp_table_warns_about_misleading_reads() -> None:
    for table in _source()["tables"]:
        warnings = "\n".join(table["warnings"])
        assert "Always filter MEASURE" in warnings
        assert "not price levels" in warnings
        assert "Check max(TIME_PERIOD)" in warnings
