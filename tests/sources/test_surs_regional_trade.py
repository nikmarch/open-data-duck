from __future__ import annotations

import json
import re
from pathlib import Path

import duckdb

from odd.registry import load_registry


SOURCE_ID = "surs.regional-trade"
NAMESPACE = "odd.surs_regional_trade.latest"
BASE_URL = "https://pxweb.stat.si/SiStatData/api/v1/en/Data/"
# table id -> (PxWeb table, {PxWeb dimension: column} in the order of the cube)
TABLES = {
    "trade_by_region_country": (
        "2430113S.px",
        {"DRŽAVA": "country_code", "STATISTIČNA REGIJA": "region_code", "LETO": "year", "TOK BLAGA": "flow_code"},
    ),
    "trade_by_region_quarterly": (
        "2430114S.px",
        {"TOK BLAGA": "flow_code", "STATISTIČNA REGIJA": "region_code", "ČETRTLETJE": "quarter"},
    ),
}
REGIONS = {"0": "SLOVENIA", "02": "Podravska"}
FLOWS = {"1": "Imports", "2": "Exports"}
POST = r"open_data_pxweb_v1_post\(\s*'([^']+)',\s*'(\{.*?\})'\s*\)"
# Words the native source SQL policy rejects, also inside string literals.
BLOCKED_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
}  # fmt: skip


def _source() -> dict:
    registry = load_registry(Path("registry/sources.yml"))
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _tables() -> dict[str, dict]:
    return {table["id"]: table for table in _source()["tables"]}


def _facades() -> dict[str, str]:
    rows = duckdb.connect().execute(_source()["discovery"]["discover_sql"]).fetchall()
    assert [(name, reader) for name, reader, _ in rows] == [(name, "sql") for name in TABLES]
    return {name: sql for name, _, sql in rows}


def _run_offline(table_id: str, tmp_path: Path, labels: list[dict[str, str]], cells: list[tuple]) -> list[tuple]:
    """Run the real facade SQL on local labels (one dict per dimension) and (code, ..., value) cells."""
    px_table, dimensions = TABLES[table_id]
    variables = [
        {"code": code, "values": list(names), "valueTexts": list(names.values())} for code, names in zip(dimensions, labels, strict=True)
    ]
    metadata = tmp_path / "metadata.json"
    metadata.write_text(json.dumps({"title": "t", "variables": variables}), encoding="utf-8")
    values = ", ".join(
        "(" + ", ".join(f"'{code}'" for code in codes) + f", {'NULL' if value is None else value}::DOUBLE)" for *codes, value in cells
    )
    sql = _facades()[table_id].replace(f"read_text('{BASE_URL}{px_table}')", f"read_text('{metadata}')")
    sql = re.sub(POST, lambda _: f"(VALUES {values})", sql, flags=re.S)
    assert "https://" not in sql
    result = duckdb.connect().sql(sql)
    hints = _tables()[table_id]["columns_hint"]
    assert result.columns == list(hints)
    for name, column_type in zip(result.columns, result.types, strict=True):
        assert f"({column_type}" in hints[name]
    return sorted(result.fetchall())


def test_surs_regional_trade_is_an_attribution_only_pxweb_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["categories"] == ["trade"]
    assert source["geography"] == [{"level": "country", "code": "SI"}]
    assert source["license_url"] == "https://www.stat.si/StatWeb/en/StaticPages/Index/Copyright"
    assert "Source: SURS" in source["attribution"]
    assert "acknowledged as the source" in source["attribution"]
    assert all(Path(px_table).stem in source["attribution"] for px_table, _ in TABLES.values())
    assert [table["ref"] for table in source["tables"]] == [f"{NAMESPACE}.{name}" for name in TABLES]


def test_surs_regional_trade_reads_each_whole_table_without_head() -> None:
    discovery = _source()["discovery"]
    discover_sql = discovery["discover_sql"]
    # The API answers HEAD with 400 unless the URL is in the cache.
    assert discovery["force_download"] is True
    assert not set(re.findall(r"[a-z0-9_]+", discover_sql.lower())) & BLOCKED_TOKENS
    assert discover_sql.count(";") == 1
    for name, sql in _facades().items():
        px_table, dimensions = TABLES[name]
        assert set(re.findall(r"https://[^']+", sql)) == {BASE_URL + px_table}
        assert re.findall(POST, sql, re.S) == [(BASE_URL + px_table, '{"query":[]}')]
        assert f"d({', '.join(dimensions.values())}, value)" in sql


def test_surs_country_facade_labels_codes_and_keeps_hidden_cells(tmp_path: Path) -> None:
    labels = [{"0": "Countries - TOTAL", "KG": "Kyrgyz,  Republic"}, REGIONS, {"2025": "2025"}, FLOWS]
    cells = [("0", "0", "2025", "1", 9), ("KG", "02", "2025", "2", None), ("KG", "0", "2025", "2", 4)]

    assert _run_offline("trade_by_region_country", tmp_path, labels, cells) == [
        ("0", "Countries - TOTAL", "0", "Slovenia", 2025, "1", "Imports", 9.0),
        ("KG", "Kyrgyz, Republic", "0", "Slovenia", 2025, "2", "Exports", 4.0),
        ("KG", "Kyrgyz, Republic", "02", "Podravska", 2025, "2", "Exports", None),
    ]


def test_surs_quarterly_facade_labels_codes(tmp_path: Path) -> None:
    cells = [("1", "0", "2026Q3", 9), ("2", "02", "2026Q3", 4)]

    assert _run_offline("trade_by_region_quarterly", tmp_path, [FLOWS, REGIONS, {"2026Q3": "2026Q3"}], cells) == [
        ("0", "Slovenia", "2026Q3", "1", "Imports", 9.0),
        ("02", "Podravska", "2026Q3", "2", "Exports", 4.0),
    ]


def test_surs_regional_trade_validation_pairs_select_the_same_slice() -> None:
    for name, table in _tables().items():
        px_table, dimensions = TABLES[name]
        [validation] = table["validations"]
        direct_sql, odd_sql = validation["direct_sql"], validation["odd_sql"]
        assert validation["id"] == table["ref"]
        assert validation["compare"] == "exact"
        assert f"FROM {table['ref']}\n" in odd_sql

        [(url, body)] = re.findall(POST, direct_sql, re.S)
        selections = {item["code"]: item["selection"]["values"] for item in json.loads(body)["query"]}
        assert url == BASE_URL + px_table
        assert list(selections) == list(dimensions)
        assert f"AS d({', '.join(dimensions.values())}, value)" in direct_sql
        rows = 1
        for code, column in dimensions.items():
            rows *= len(selections[code])
            listed = re.search(rf"\b{column} IN \(([^)]*)\)", odd_sql)
            if listed is None:
                assert (column, selections[code]) == ("flow_code", ["1", "2"])
            else:
                assert re.findall(r"\w+", listed[1]) == selections[code]
        assert validation["limit"] == rows
        assert direct_sql[direct_sql.index("ORDER BY") :] == odd_sql[odd_sql.index("ORDER BY") :]


def test_surs_regional_trade_warns_about_its_traps() -> None:
    shared = ("thousands of euros, not euros", "where the enterprise is located", "keep '13' (unknown)", "June 2027")
    traps = {
        "trade_by_region_country": ("NULL does not mean zero", "confidential", "Do not sum countries and regions together"),
        "trade_by_region_quarterly": ("Do not mix 2026 with surs.sistat.trade", "provisional", "No partner countries"),
    }
    for name, table in _tables().items():
        warnings = "\n".join(table["warnings"])
        for trap in shared + traps[name]:
            assert trap in warnings
