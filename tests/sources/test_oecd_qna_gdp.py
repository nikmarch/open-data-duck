from __future__ import annotations

import json
from pathlib import Path

import duckdb

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "oecd.qna.gdp"
NAMESPACE = "odd.oecd_qna.latest"
BASE_URL = (
    "https://sdmx.oecd.org/public/rest/data/OECD.SDD.NAD,DSD_NAMAIN1@DF_QNA,1.1/"
)
URLS = {
    "gdp_growth": f"{BASE_URL}Q.Y..S1..B1GQ._Z._Z._Z.PC.L.G1+GY.T0102?format=csvfile",
    "gdp_volume_ppp": f"{BASE_URL}Q.Y..S1..B1GQ._Z._Z._Z.USD_PPP.LR.LA.T0102?format=csvfile",
}
HEADER = (
    "DATAFLOW,FREQ,ADJUSTMENT,REF_AREA,SECTOR,COUNTERPART_SECTOR,TRANSACTION,INSTR_ASSET,ACTIVITY,"
    "EXPENDITURE,UNIT_MEASURE,PRICE_BASE,TRANSFORMATION,TABLE_IDENTIFIER,TIME_PERIOD,OBS_VALUE,"
    "REF_YEAR_PRICE,BASE_PER,CONF_STATUS,DECIMALS,OBS_STATUS,UNIT_MULT,CURRENCY"
)
FLOW = "OECD.SDD.NAD:DSD_NAMAIN1@DF_QNA(1.1)"


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _discovered() -> dict[str, tuple]:
    rows = duckdb.connect().execute(_source()["discovery"]["discover_sql"]).fetchall()
    return {row[0]: row[1:] for row in rows}


def _read(tmp_path: Path, table_id: str, line: str) -> list[tuple]:
    sample = tmp_path / f"{table_id}.csv"
    sample.write_text(f"{HEADER}\r\n{line}\r\n", newline="")
    options = json.loads(_discovered()[table_id][3])
    relation = duckdb.connect().read_csv(str(sample), header=options["header"], columns=options["columns"])
    return relation.project("REF_AREA, TIME_PERIOD, OBS_VALUE, REF_YEAR_PRICE, CONF_STATUS, UNIT_MULT").fetchall()


def test_oecd_qna_declares_growth_and_volume_tables() -> None:
    source = _source()
    assert source["status"] == "candidate"
    assert source["license_url"] == "https://www.oecd.org/en/about/terms-conditions.html"
    assert source["attribution"].startswith("OECD (<year>), Quarterly National Accounts")
    assert [table["ref"] for table in source["tables"]] == [f"{NAMESPACE}.{name}" for name in URLS]
    assert {name: row[:3] for name, row in _discovered().items()} == {
        name: ("read_csv", url, None) for name, url in URLS.items()
    }


def test_oecd_qna_keys_fill_all_thirteen_dimensions() -> None:
    """The API answers HTTP 403 when the key has the wrong number of slots."""
    for _, path, _, _ in _discovered().values():
        key = path.removeprefix(BASE_URL).split("?")[0]
        assert len(key.split(".")) == 13


def test_oecd_qna_reader_options_fit_the_sdmx_csv(tmp_path: Path) -> None:
    for table in _source()["tables"]:
        options = json.loads(_discovered()[table["id"]][3])
        assert list(options["columns"]) == HEADER.split(",")
        assert list(table["columns_hint"]) == HEADER.split(",")

    # CONF_STATUS 'F' means free; type detection would read it as false.
    assert _read(
        tmp_path,
        "gdp_growth",
        f"{FLOW},Q,Y,USA,S1,S1,B1GQ,_Z,_Z,_Z,PC,L,G1,T0102,2025-Q2,0.990900167,,,F,1,A,0,_Z",
    ) == [("USA", "2025-Q2", 0.990900167, None, "F", 0)]
    assert _read(
        tmp_path,
        "gdp_volume_ppp",
        f"{FLOW},Q,Y,USA,S1,S1,B1GQ,_Z,_Z,_Z,USD_PPP,LR,LA,T0102,2025-Q1,24921982.8,2020,,F,1,A,6,USD",
    ) == [("USA", "2025-Q1", 24921982.8, 2020, "F", 6)]


def test_oecd_qna_validation_pairs_compare_the_same_rows() -> None:
    for table in _source()["tables"]:
        (validation,) = table["validations"]
        assert validation["id"] == table["ref"]
        assert f"read_csv('{URLS[table['id']]}'" in validation["direct_sql"]
        assert f"FROM {table['ref']}\n" in validation["odd_sql"]
        assert validation["direct_sql"].split("WHERE")[1] == validation["odd_sql"].split("WHERE")[1]


def test_every_oecd_qna_table_carries_the_licence_conditions() -> None:
    """The licence was accepted on condition that each table has both warnings."""
    for table in _source()["tables"]:
        warnings = "\n".join(table["warnings"])
        assert "third-party restrictions" in warnings
        assert "60 downloads per hour" in warnings


def test_oecd_qna_warns_about_misleading_reads() -> None:
    growth, volume = ("\n".join(table["warnings"]) for table in _source()["tables"])
    assert "Always filter TRANSFORMATION" in growth
    assert "G1 is not annualised" in growth
    assert "Do not sum four quarters" in volume
    assert "CHN has no rows here" in volume
