from __future__ import annotations

import json
import re
from pathlib import Path

import duckdb

from odd.registry import load_registry

SOURCE_ID = "dzs.cpi"
NAMESPACE = "odd.dzs.latest"
MAIN, DETAIL = "cpi_by_ecoicop_monthly", "cpi_by_ecoicop_detail_monthly"
TABLE_URL = (
    "https://web.dzs.hr/PXWeb/api/v1/en/Cijene/Indeksi%20potro%C5%A1a%C4%8Dkih%20cijena/"
    "Indeksi%20potro%C5%A1a%C4%8Dkih%20cijena%20%E2%80%93%20ECOICOP%2C%20ver.%202/ME_PS09.px"
)
ITEM, INDICATOR, MONTH = "ECOICOP, ver. 2", "Indikatori", "Mjesec"
MAX_CELLS = 100_000  # portal ?config: maxCells
BLOCKED_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
}


def _source() -> dict:
    registry = load_registry(Path("registry/sources.yml"))
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _tables() -> dict[str, dict]:
    return {table["id"]: table for table in _source()["tables"]}


def _facades() -> dict[str, str]:
    rows = duckdb.connect().execute(_source()["discovery"]["discover_sql"]).fetchall()
    assert [(name, reader) for name, reader, _ in rows] == [(MAIN, "sql"), (DETAIL, "sql")]
    return {name: sql for name, _, sql in rows}


def _selections(sql: str) -> dict[str, dict]:
    ((url, body),) = re.findall(r"open_data_pxweb_v1_post\(\s*'([^']+)',\s*'([^']+)'\s*\)", sql)
    assert url == TABLE_URL
    return {item["code"]: item["selection"] for item in json.loads(body)["query"]}


def _run_offline(table_id: str, cube: str, metadata: Path | None = None) -> list[tuple]:
    """Run the real facade SQL with an offline cube and, for the names, a metadata file."""
    sql, posts = re.subn(r"open_data_pxweb_v1_post\(.*?\}'\s*\)", f"(VALUES {cube})", _facades()[table_id], flags=re.S)
    assert posts == 1
    if metadata is not None:
        sql = sql.replace(TABLE_URL, str(metadata))
    assert "https://" not in sql
    result = duckdb.connect().execute(f"SELECT * FROM ({sql}) ORDER BY ecoicop, indicator, month")
    assert [column[0] for column in result.description] == list(_tables()[table_id]["columns_hint"])
    return result.fetchall()


def test_dzs_cpi_is_an_attribution_only_pxweb_source() -> None:
    source = _source()
    assert source["status"] == "candidate"
    assert source["categories"] == ["economy-labor"]
    assert source["geography"] == [{"level": "country", "code": "HR"}]
    assert source["license_url"] == "https://web.dzs.hr/Hrv/about_us/Legals/Open%20Licence.pdf"
    assert "Open Licence of the Republic of Croatia" in source["attribution"]
    assert source["release"]["latest"] == {"method": "static-pxweb-v1-post-query", "url": TABLE_URL}
    assert source["discovery"]["namespace"] == NAMESPACE
    assert [table["ref"] for table in source["tables"]] == [f"{NAMESPACE}.{MAIN}", f"{NAMESPACE}.{DETAIL}"]


def test_dzs_cpi_facades_stay_under_the_cell_cap() -> None:
    facades = _facades()
    main, detail = _selections(facades[MAIN]), _selections(facades[DETAIL])

    # Main groups, every month and indicator: leaves room for decades of new months.
    codes = ["00", *(f"{n:02}" for n in range(1, 14)), *(f"PA{n}" for n in range(1001, 1012))]
    assert main == {ITEM: {"filter": "item", "values": codes}}
    assert len(codes) * 4 * 336 < MAX_CELLS / 2
    # Every item and indicator, a moving window of months.
    assert detail == {MONTH: {"filter": "top", "values": ["36"]}}
    assert 522 * 4 * 36 < MAX_CELLS


def test_dzs_cpi_discovery_has_no_tokens_the_native_check_refuses() -> None:
    sql = _source()["discovery"]["discover_sql"].lower()
    assert not BLOCKED_TOKENS & set(re.findall(r"[a-z0-9_]+", sql))


def test_dzs_cpi_main_facade_names_every_group() -> None:
    codes = _selections(_facades()[MAIN])[ITEM]["values"]
    rows = _run_offline(MAIN, ", ".join(f"('{code}', '4', '2026M11', 105.9::DOUBLE)" for code in codes))

    assert len(rows) == len(codes)
    assert all(row[1] and row[3] == "indices (2025 = 100)" for row in rows)
    names = {row[0]: row[1] for row in rows}
    assert names["07"] == "TRANSPORT"
    assert names["PA1008"] == "Energy"


def test_dzs_cpi_detail_facade_joins_names_and_levels(tmp_path: Path) -> None:
    items = {
        "00": "00  CONSUMER PRICE INDEX – TOTAL",
        "011": "01.1  FOOD",
        "011513": "01.1.5.1.3  Olive oil",
        "PA1008": "Energy",
    }
    variables = [
        {"code": ITEM, "text": "ECOICOP ver. 2", "values": list(items), "valueTexts": list(items.values())},
        {"code": INDICATOR, "text": "Indicators", "values": ["1"], "valueTexts": ["annual"]},
    ]
    metadata = tmp_path / "meta.json"
    metadata.write_text(json.dumps({"title": "Table 1.2", "variables": variables}), encoding="utf-8")
    cube = ", ".join(f"('{code}', '1', '2026M11', 4.0::DOUBLE)" for code in items)

    annual = "annual rates of change (current month/same month of the previous year), %"
    assert _run_offline(DETAIL, cube, metadata) == [
        ("00", "CONSUMER PRICE INDEX – TOTAL", 0, "1", annual, "2026M11", 4.0),
        ("011", "FOOD", 2, "1", annual, "2026M11", 4.0),
        ("011513", "Olive oil", 5, "1", annual, "2026M11", 4.0),
        ("PA1008", "Energy", None, "1", annual, "2026M11", 4.0),
    ]


def test_dzs_cpi_validation_pairs_select_the_same_slice() -> None:
    for table in _tables().values():
        (validation,) = table["validations"]
        direct_sql, odd_sql = validation["direct_sql"], validation["odd_sql"]
        assert validation["id"] == table["ref"]
        assert validation["compare"] == "exact"
        assert f"FROM {table['ref']}\n" in odd_sql

        selections = _selections(direct_sql)
        rows = 1
        for dimension, column in ((ITEM, "ecoicop"), (INDICATOR, "indicator"), (MONTH, "month")):
            values = selections[dimension]["values"]
            rows *= len(values)
            assert f'"{dimension}" AS {column}' in direct_sql
            assert f"{column} IN ({', '.join(map(repr, values))})" in odd_sql
        assert validation["limit"] == rows
        tail = f"ORDER BY ecoicop, indicator, month\nLIMIT {rows};"
        assert tail in direct_sql and tail in odd_sql


def test_dzs_cpi_warns_about_its_traps() -> None:
    warnings = {table_id: "\n".join(table["warnings"]) for table_id, table in _tables().items()}
    for text in warnings.values():
        for trap in ("Always filter indicator", "2025 = 100", "HTTP 429", "eurostat.hicp"):
            assert trap in text
    assert "start in 2014M12" in warnings[MAIN]
    assert "HTTP 403" in warnings[DETAIL] and "The window moves" in warnings[DETAIL]
