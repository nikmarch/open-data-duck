from __future__ import annotations

import re
from pathlib import Path

import duckdb

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "oecd.agri-outlook.projections"
NAMESPACE = "odd.oecd_fao.latest"
TABLE_REF = f"{NAMESPACE}.outlook"
BASE_URL = "https://sdmx.oecd.org/public/rest/data/OECD.TAD.ATM,DSD_AGR@DF_OUTLOOK_2026_2035,/"
HEADER = [
    "DATAFLOW", "REF_AREA", "FREQ", "COMMODITY", "MEASURE", "UNIT_MEASURE", "VERSION_ID",
    "TIME_PERIOD", "OBS_VALUE", "OBS_STATUS", "UNIT_MULT", "DECIMALS", "CONVENTION",
]


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _table() -> dict:
    (table,) = _source()["tables"]
    return table


def test_agri_outlook_declares_one_api_facade() -> None:
    source = _source()
    assert source["status"] == "candidate"
    assert source["license_url"] == "https://www.oecd.org/en/about/terms-conditions.html"
    assert source["attribution"].startswith("OECD/FAO (2026), OECD-FAO Agricultural Outlook 2026-2035")
    assert source["discovery"]["namespace"] == NAMESPACE

    table = _table()
    assert table["ref"] == TABLE_REF
    rows = duckdb.connect().execute(source["discovery"]["discover_sql"]).fetchall()
    assert rows == [("outlook", "open_data_api_query", table["api"]["path"])]


def test_agri_outlook_key_always_sends_all_six_slots() -> None:
    """The API answers 403 'Not enough key values' to a key with fewer than 6 slots."""
    api = _table()["api"]
    assert api["dialect"] == "sdmx"
    assert api["path"].startswith(BASE_URL)
    key, query = api["path"].removeprefix(BASE_URL).split("?")
    # REF_AREA.FREQ.COMMODITY.MEASURE.UNIT_MEASURE.VERSION_ID; the last two are wildcards.
    assert key.split(".") == ["{REF_AREA}", "A", "{COMMODITY}", "{MEASURE}", "", ""]
    assert query == "startPeriod={TIME_PERIOD:min}&endPeriod={TIME_PERIOD:max}&format=csvfile"


def test_agri_outlook_requires_only_the_measure() -> None:
    """Without MEASURE a query would download 88 MB and mix tonnes, prices and calories."""
    table = _table()
    filters = table["api"]["filters"]
    assert {name for name, spec in filters.items() if spec.get("required")} == {"MEASURE"}
    # Optional slots must be wildcards: a hidden default would drop rows without telling the user.
    for name in ("REF_AREA", "COMMODITY"):
        assert filters[name]["default"] == ""
    for where in table["pushed_filter"].values():
        assert "MEASURE" in where


def test_agri_outlook_columns_follow_the_sdmx_csv_header(tmp_path: Path) -> None:
    """api.columns map by position. UNIT_MEASURE 'T' must stay text; DuckDB sniffs it as BOOLEAN."""
    table = _table()
    columns = table["api"]["columns"]
    assert list(columns) == HEADER
    assert list(table["columns_hint"]) == HEADER

    flow = "OECD.TAD.ATM:DSD_AGR@DF_OUTLOOK_2026_2035(1.1)"
    sample = tmp_path / "outlook.csv"
    sample.write_text(
        f"{','.join(HEADER)}\r\n"
        f"{flow},AUS,A,CPC_0111,QP,T,AO_2026_2035,2025,35585,A,3,2,_Z\r\n"
        f"{flow},COL,A,CPC_EX_222121,QP,T,AO_2026_2035,1990,9E-05,A,3,2,_Z\r\n",
        newline="",
    )
    relation = duckdb.connect().read_csv(str(sample), header=True, columns=columns)
    assert relation.project("REF_AREA, UNIT_MEASURE, TIME_PERIOD, OBS_VALUE, UNIT_MULT").fetchall() == [
        ("AUS", "T", 2025, 35585.0, 3),
        ("COL", "T", 1990, 0.00009, 3),
    ]


def test_agri_outlook_validation_pair_selects_the_same_key() -> None:
    (validation,) = _table()["validations"]
    assert validation["id"] == TABLE_REF
    assert validation["compare"] == "exact"
    url = f"{BASE_URL}AUS+CAN+W.A.CPC_0111.QP..?startPeriod=2025&endPeriod=2035&format=csvfile"
    assert f"read_csv('{url}'" in validation["direct_sql"]
    assert "TIME_PERIOD IN (2025, 2035)" in validation["direct_sql"]
    assert f"FROM {TABLE_REF}\n" in validation["odd_sql"]
    for predicate in (
        "MEASURE = 'QP'",
        "COMMODITY = 'CPC_0111'",
        "REF_AREA IN ('AUS', 'CAN', 'W')",
        "TIME_PERIOD IN (2025, 2035)",
    ):
        assert predicate in validation["odd_sql"]


def test_agri_outlook_carries_the_licence_conditions_and_reading_warnings() -> None:
    """OECD sources were accepted on condition that each table has the first two warnings."""
    warnings = "\n".join(_table()["warnings"])
    assert "third-party restrictions" in warnings
    assert "60 downloads per hour" in warnings
    assert "model projections, not observations" in warnings
    assert "placeholders for zero" in warnings
    assert "Apply UNIT_MULT" in warnings
    assert "dollars per barrel" in warnings


def test_agri_outlook_documents_measure_and_area_codes() -> None:
    hints = _table()["columns_hint"]
    for code in (
        "AH", "BF", "CI", "CR", "ECOE_TOT", "EX", "FE", "FO", "FOA", "FO_DES_TOT", "FO_DFS_PROT",
        "FO_PC", "IM", "OU", "PP", "QC", "QP", "QP_BD", "QP_ET", "ST", "WP", "YLD",
    ):
        assert re.search(rf"\b{code}\b", hints["MEASURE"])
    for code in ("W", "OECD", "EU", "DPDC", "DPGC", "F", "S", "E", "A2", "A8", "O"):
        assert re.search(rf"\b{code}\b", hints["REF_AREA"])
