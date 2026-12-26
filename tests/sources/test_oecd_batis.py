from __future__ import annotations

import re
from pathlib import Path

import duckdb

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "oecd.batis"
NAMESPACE = "odd.oecd_batis.latest"
TABLE_REF = f"{NAMESPACE}.batis_bilateral"
BASE_URL = "https://sdmx.oecd.org/public/rest/data/OECD.SDD.TPS,DSD_BATIS@DF_BATIS,/"
KEY_ORDER = [
    "REF_AREA", "COUNTERPART_AREA", "TRADE_FLOW", "PRODUCT_TYPE", "SERVICE", "FREQ", "UNIT_MEASURE", "ADJUSTMENT",
]
FIXED_SLOTS = {"PRODUCT_TYPE": "S", "FREQ": "A", "UNIT_MEASURE": "USD_EXC"}
HEADER = [
    "DATAFLOW", *KEY_ORDER, "TIME_PERIOD", "OBS_VALUE", "OBS_STATUS", "METHODOLOGY_TYPE", "UNIT_MULT", "CURRENCY", "DECIMALS",
]


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _table() -> dict:
    (table,) = _source()["tables"]
    return table


def test_batis_declares_one_api_facade() -> None:
    source = _source()
    assert source["status"] == "candidate"
    assert source["license_url"] == "https://www.oecd.org/en/about/terms-conditions.html"
    assert source["attribution"].startswith("OECD-WTO (<year>), Balanced Trade in Services (BaTIS)")
    assert source["discovery"]["namespace"] == NAMESPACE

    table = _table()
    assert table["ref"] == TABLE_REF
    rows = duckdb.connect().execute(source["discovery"]["discover_sql"]).fetchall()
    assert rows == [("batis_bilateral", "open_data_api_query", table["api"]["path"])]


def test_batis_key_always_sends_all_eight_slots() -> None:
    """The API answers 403 'Not enough key values' to a key with fewer than 8 slots."""
    api = _table()["api"]
    assert api["dialect"] == "sdmx"
    assert api["path"].startswith(BASE_URL)
    key, query = api["path"].removeprefix(BASE_URL).split("?")
    assert key.split(".") == [FIXED_SLOTS.get(name, f"{{{name}}}") for name in KEY_ORDER]
    assert query == "startPeriod={TIME_PERIOD:min}&endPeriod={TIME_PERIOD:max}&format=csvfile"


def test_batis_requires_reporter_and_variant() -> None:
    """Reporter keeps reads small; variant stops the same trade from being counted three times."""
    table = _table()
    filters = table["api"]["filters"]
    assert {name for name, spec in filters.items() if spec.get("required")} == {"REF_AREA", "ADJUSTMENT"}
    # Optional slots must be wildcards: a hidden default would drop rows without telling the user.
    for name in ("COUNTERPART_AREA", "TRADE_FLOW", "SERVICE"):
        assert filters[name]["default"] == ""
    for where in table["pushed_filter"].values():
        assert "REF_AREA" in where
        assert "ADJUSTMENT" in where


def test_batis_columns_follow_the_sdmx_csv_header(tmp_path: Path) -> None:
    """api.columns map by position, so their order must be the order of the CSV header."""
    table = _table()
    columns = table["api"]["columns"]
    assert list(columns) == HEADER
    assert list(table["columns_hint"]) == HEADER

    flow = "OECD.SDD.TPS:DSD_BATIS@DF_BATIS(1.0)"
    sample = tmp_path / "batis.csv"
    sample.write_text(
        f"{','.join(HEADER)}\r\n"
        f"{flow},FRA,GBR,M,S,S,A,USD_EXC,N,2023,31652.122275,A,,6,USD,2\r\n"
        f"{flow},VEN,KHM,X,S,S,A,USD_EXC,B,2010,0,I,,6,USD,2\r\n",
        newline="",
    )
    relation = duckdb.connect().read_csv(str(sample), header=True, columns=columns)
    assert relation.project("REF_AREA, ADJUSTMENT, TIME_PERIOD, OBS_VALUE, METHODOLOGY_TYPE, UNIT_MULT").fetchall() == [
        ("FRA", "N", 2023, 31652.122275, None, 6),
        ("VEN", "B", 2010, 0.0, None, 6),
    ]


def test_batis_validation_pair_selects_the_same_key() -> None:
    (validation,) = _table()["validations"]
    assert validation["id"] == TABLE_REF
    assert validation["compare"] == "exact"
    url = f"{BASE_URL}FRA.CHN+GBR+W..S.S.A.USD_EXC.B+N?startPeriod=2023&endPeriod=2023&format=csvfile"
    assert f"read_csv('{url}'" in validation["direct_sql"]
    assert f"FROM {TABLE_REF}\n" in validation["odd_sql"]
    for predicate in (
        "REF_AREA = 'FRA'",
        "COUNTERPART_AREA IN ('CHN', 'GBR', 'W')",
        "SERVICE = 'S'",
        "ADJUSTMENT IN ('B', 'N')",
        "TIME_PERIOD = 2023",
    ):
        assert predicate in validation["odd_sql"]


def test_batis_carries_the_licence_conditions_and_counting_warnings() -> None:
    """OECD sources were accepted on condition that each table has the first two warnings."""
    warnings = "\n".join(_table()["warnings"])
    assert "third-party restrictions" in warnings
    assert "60 downloads per hour" in warnings
    assert "never sum across them" in warnings
    assert "Exclude W from COUNTERPART_AREA" in warnings
    assert "not official national figures" in warnings


def test_batis_documents_service_and_variant_codes() -> None:
    hints = _table()["columns_hint"]
    for code in ("S", "SA", "SDB", "SI2", "SK2", "SL", "SOX", "SOX1", "SPX1", "SPX4"):
        assert re.search(rf"\b{code}\b", hints["SERVICE"])
    for code in "BFN":
        assert f"'{code}'" in hints["ADJUSTMENT"]
