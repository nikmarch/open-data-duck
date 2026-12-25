from __future__ import annotations

import json
from pathlib import Path

import duckdb

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "oecd.bimts.hs2017-2d"
NAMESPACE = "odd.oecd_bimts.latest"
BASE_URL = "https://sdmx.oecd.org/public/rest/data/OECD.SDD.TPS,DSD_BIMTS@DF_BIMTS_HS2017_2D,/"
URLS = {
    "bilateral_totals": f"{BASE_URL}..X.C._Z._T.A.USD_EXC.B?startPeriod=2022&format=csvfile",
    "usa_exports_hs2": f"{BASE_URL}USA..X.C._Z..A.USD_EXC.B?startPeriod=2022&format=csvfile",
}
HEADER = (
    "DATAFLOW,REF_AREA,COUNTERPART_AREA,TRADE_FLOW,PRODUCT_TYPE,PRODUCT_CPA,PRODUCT_HS,FREQ,UNIT_MEASURE,"
    "ADJUSTMENT,TIME_PERIOD,OBS_VALUE,OBS_STATUS,METHODOLOGY_TYPE,UNIT_MULT,DECIMALS"
)


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _tables() -> dict[str, dict]:
    return {table["id"]: table for table in _source()["tables"]}


def _discovered() -> dict[str, tuple]:
    rows = duckdb.connect().execute(_source()["discovery"]["discover_sql"]).fetchall()
    return {row[0]: row[1:] for row in rows}


def test_oecd_bimts_declares_two_keyed_tables() -> None:
    source = _source()
    assert source["status"] == "candidate"
    assert source["license_url"] == "https://www.oecd.org/en/about/terms-conditions.html"
    assert source["attribution"].startswith("OECD (<year>), Balanced International Merchandise Trade Statistics (BIMTS)")
    assert {table["id"]: table["ref"] for table in source["tables"]} == {name: f"{NAMESPACE}.{name}" for name in URLS}

    discovered = _discovered()
    assert {name: row[:3] for name, row in discovered.items()} == {
        name: ("read_csv", url, None) for name, url in URLS.items()
    }


def test_oecd_bimts_reader_options_fit_the_sdmx_csv(tmp_path: Path) -> None:
    flow = "OECD.SDD.TPS:DSD_BIMTS@DF_BIMTS_HS2017_2D(1.1)"
    sample = tmp_path / "bimts.csv"
    sample.write_text(
        f"{HEADER}\r\n"
        f"{flow},LKA,AUS,X,C,_Z,_T,A,USD_EXC,B,2022,272.112454491925,E,AG,6,2\r\n"
        f"{flow},USA,AFG,X,C,_Z,HS17_99,A,USD_EXC,B,2023,2.91483736006221E-12,E,AG,6,2\r\n",
        newline="",
    )
    for name, row in _discovered().items():
        options = json.loads(row[3])
        assert list(options["columns"]) == HEADER.split(",")
        assert list(_tables()[name]["columns_hint"]) == HEADER.split(",")

        relation = duckdb.connect().read_csv(str(sample), header=options["header"], columns=options["columns"])
        assert relation.project("REF_AREA, PRODUCT_HS, TIME_PERIOD, OBS_VALUE, UNIT_MULT").fetchall() == [
            ("LKA", "_T", 2022, 272.112454491925, 6),
            ("USA", "HS17_99", 2023, 2.91483736006221e-12, 6),
        ]


def test_oecd_bimts_validation_pairs_compare_the_same_rows() -> None:
    for name, table in _tables().items():
        (validation,) = table["validations"]
        assert validation["id"] == table["ref"]
        assert validation["compare"] == "exact"
        assert f"read_csv('{URLS[name]}'" in validation["direct_sql"]
        assert f"FROM {table['ref']}\n" in validation["odd_sql"]
        assert validation["direct_sql"].split("WHERE")[1] == validation["odd_sql"].split("WHERE")[1]


def test_every_oecd_bimts_table_carries_the_licence_conditions() -> None:
    """The licence was accepted on condition that each table has both warnings."""
    for table in _tables().values():
        warnings = "\n".join(table["warnings"])
        assert "third-party restrictions" in warnings
        assert "60 downloads per hour" in warnings


def test_oecd_bimts_warns_about_double_counting() -> None:
    tables = _tables()
    for table in tables.values():
        warnings = "\n".join(table["warnings"])
        assert "double count" in warnings
        assert "B_ADJ_RX" in warnings
    assert "REF_AREA = COUNTERPART_AREA" in "\n".join(tables["bilateral_totals"]["warnings"])
    assert "HS17_99 (not specified) is left out of _T" in "\n".join(tables["usa_exports_hs2"]["warnings"])
