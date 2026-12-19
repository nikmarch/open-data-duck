from __future__ import annotations

import re
from pathlib import Path

import duckdb

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "mof_tw.trade"
NAMESPACE = "odd.mof_tw.latest"
STATIC_BASE = "https://service.mof.gov.tw/public/data/statistic/trade/"
HS_URL = (
    "https://web02.mof.gov.tw/njswww/webMain.aspx?sys=220&ym=9000&kind=21&type=4&funid=i9901"
    "&cycle=41&outmode=12&compmode=00&outkind=1&fldspc=0,1,3,4,&codlst0=11&codspc1=0,20,&utf=1"
)
FILES = {
    "partner_trade": ("u2010ex.csv", "u2010im.csv"),
    "partner_trade_1981_2000": ("u2011ex.csv", "u2011im.csv"),
}
COLUMNS = {
    "partner_trade": ["period", "year", "month", "flow", "partner", "usd_thousand"],
    "partner_trade_1981_2000": ["year", "flow", "partner", "usd_thousand"],
    "hs_section_major_partners": ["period", "year", "month", "partner", "flow", "hs_section", "usd_thousand"],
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


def _swap_reads(path: str, replacements: dict[str, str]) -> str:
    """Replace each remote read_csv(...) call with an inline VALUES relation."""
    local_sql = path
    for url, values in replacements.items():
        pattern = re.compile(r"read_csv\('" + re.escape(url) + r"'[^)]*\)")
        assert pattern.search(local_sql), url
        local_sql = pattern.sub(values, local_sql, count=1)
    assert "read_csv(" not in local_sql
    return local_sql


def test_mof_tw_trade_is_an_open_government_data_big5_csv_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["authority"].startswith("Ministry of Finance, R.O.C. (Taiwan), Department of Statistics")
    assert source["license_url"] == "https://data.gov.tw/license"
    assert "Open Government Data License, version 1.0" in source["attribution"]
    assert "財政部統計處" in source["attribution"]
    assert source["requirements"] == {"duckdb_extensions": ["httpfs", "encodings"]}
    assert source["release"]["latest"]["url"] == f"{STATIC_BASE}u2010ex.csv"
    assert source["discovery"]["namespace"] == NAMESPACE
    assert list(_tables()) == list(COLUMNS)


def test_mof_tw_discovery_is_safe_source_controlled_sql() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]

    # Native ValidateSourceControlledSql splits on every non-alphanumeric char;
    # 'exports'/'imports' literals must never collapse to a bare export/import token.
    assert not set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower())) & BLOCKED_TOKENS
    assert discover_sql.count(";") == 1

    rows = _discovery_rows()
    assert list(rows) == list(COLUMNS)
    for name, reader, path in rows.values():
        assert reader == "sql"
        assert ";" not in path
        assert not set(re.findall(r"[A-Za-z0-9_]+", path.lower())) & BLOCKED_TOKENS
        assert "INTO NAME" in path  # every table is an UNPIVOT of a wide file
    for name, (exports, imports) in FILES.items():
        path = rows[name][2]
        for member in (exports, imports):
            assert f"read_csv('{STATIC_BASE}{member}', header = true, all_varchar = true, encoding = 'big5')" in path
        assert "'exports' AS flow" in path and "'imports' AS flow" in path
    # The two partner files differ in the exact first header ("Unit:" vs "Unit :").
    assert '"Exports to Country (Unit: US$ Thousand)"' in rows["partner_trade"][2]
    assert '"Imports from Country (Unit : US$ Thousand)"' in rows["partner_trade"][2]
    assert '"Exports to Country (Unit : US$ Thousand)"' in rows["partner_trade_1981_2000"][2]
    assert f"read_csv('{HS_URL}', header = true, all_varchar = true)" in rows["hs_section_major_partners"][2]
    assert "+ 1911 AS year" in rows["hs_section_major_partners"][2]


def test_mof_tw_partner_trade_facade_unpivots_and_parses_periods() -> None:
    path = _discovery_rows()["partner_trade"][2]
    exports = (
        '(VALUES (\'2025年\', \'639961977\', \'100081018\', \'198258264\'), '
        '(\'2026年11月\', \'92731854\', \'12461834\', \'30000000\')) '
        'AS ex("Exports to Country (Unit: US$ Thousand)", "總計", "中國大陸(千元)", "美國")'
    )
    imports = (
        '(VALUES (\'2025年\', \'485110247\', \'91722167\', \'49017805\')) '
        'AS im("Imports from Country (Unit : US$ Thousand)", "總計", "中國大陸(千元)", "美國")'
    )
    local_sql = _swap_reads(path, {f"{STATIC_BASE}u2010ex.csv": exports, f"{STATIC_BASE}u2010im.csv": imports})
    rel = duckdb.connect().sql(local_sql)

    assert rel.columns == COLUMNS["partner_trade"]
    assert [str(t) for t in rel.types] == ["VARCHAR", "INTEGER", "INTEGER", "VARCHAR", "VARCHAR", "BIGINT"]
    assert rel.order("flow, period, partner").fetchall() == [
        ("2025年", 2025, None, "exports", "中國大陸", 100081018),
        ("2025年", 2025, None, "exports", "總計", 639961977),
        ("2025年", 2025, None, "exports", "美國", 198258264),
        ("2026年11月", 2026, 11, "exports", "中國大陸", 12461834),
        ("2026年11月", 2026, 11, "exports", "總計", 92731854),
        ("2026年11月", 2026, 11, "exports", "美國", 30000000),
        ("2025年", 2025, None, "imports", "中國大陸", 91722167),
        ("2025年", 2025, None, "imports", "總計", 485110247),
        ("2025年", 2025, None, "imports", "美國", 49017805),
    ]


def test_mof_tw_history_facade_strips_thousands_separators_and_dashes() -> None:
    path = _discovery_rows()["partner_trade_1981_2000"][2]
    exports = (
        "(VALUES ('1981', '22,611,197 ', '          － ', '8,163,099 ')) "
        'AS ex("Exports to Country (Unit : US$ Thousand)", "總計", "中國大陸", "美國")'
    )
    imports = (
        "(VALUES ('1981', '21199551', '0', '7971291')) "
        'AS im("Imports from Country (Unit : US$ Thousand)", "總計", "中國大陸", "美國")'
    )
    local_sql = _swap_reads(path, {f"{STATIC_BASE}u2011ex.csv": exports, f"{STATIC_BASE}u2011im.csv": imports})
    rel = duckdb.connect().sql(local_sql)

    assert rel.columns == COLUMNS["partner_trade_1981_2000"]
    assert [str(t) for t in rel.types] == ["INTEGER", "VARCHAR", "VARCHAR", "BIGINT"]
    assert rel.order("flow, partner").fetchall() == [
        (1981, "exports", "中國大陸", None),
        (1981, "exports", "總計", 22611197),
        (1981, "exports", "美國", 8163099),
        (1981, "imports", "中國大陸", 0),
        (1981, "imports", "總計", 21199551),
        (1981, "imports", "美國", 7971291),
    ]


def test_mof_tw_hs_facade_splits_headers_and_converts_roc_years() -> None:
    path = _discovery_rows()["hs_section_major_partners"][2]
    export = (
        "(VALUES ('114年', '198258264', '174567552', '－'), ('115年 11月', '30000000', '25000000', '7')) "
        'AS hs("國家別", "美國/ 出口/ 總計(千美元)", "美國/ 出口/ 16.機械及電機設備(千美元)", "東協/ 進口/ 1.活動物；動物產品(千美元)")'
    )
    local_sql = _swap_reads(path, {HS_URL: export})
    rel = duckdb.connect().sql(local_sql)

    assert rel.columns == COLUMNS["hs_section_major_partners"]
    assert [str(t) for t in rel.types] == [
        "VARCHAR", "INTEGER", "INTEGER", "VARCHAR", "VARCHAR", "VARCHAR", "BIGINT",
    ]
    assert rel.order("period, partner, hs_section").fetchall() == [
        ("114年", 2025, None, "東協", "imports", "1.活動物；動物產品", None),
        ("114年", 2025, None, "美國", "exports", "16.機械及電機設備", 174567552),
        ("114年", 2025, None, "美國", "exports", "總計", 198258264),
        ("115年 11月", 2026, 11, "東協", "imports", "1.活動物；動物產品", 7),
        ("115年 11月", 2026, 11, "美國", "exports", "16.機械及電機設備", 25000000),
        ("115年 11月", 2026, 11, "美國", "exports", "總計", 30000000),
    ]


def test_mof_tw_tables_have_matching_validation_pairs() -> None:
    for table_id, table in _tables().items():
        ref = f"{NAMESPACE}.{table_id}"
        assert table["ref"] == ref
        assert list(table["columns_hint"]) == COLUMNS[table_id]
        assert table["rows_basis"] == "full"
        assert "US$ Thousand" in "\n".join(table["warnings"])

        (validation,) = table["validations"]
        assert validation["id"] == ref
        assert validation["release"] == "latest"
        assert validation["source_release_floats"] is True
        assert validation["compare"] == "exact"

        direct_sql = validation["direct_sql"]
        odd_sql = validation["odd_sql"]
        assert "read_csv" not in odd_sql
        assert "encoding" not in odd_sql
        assert f"FROM {ref}\n" in odd_sql
        assert "INSTALL httpfs;" in direct_sql
        assert "UNPIVOT" in direct_sql
        if table_id != "hs_section_major_partners":
            assert "encoding = 'big5'" in direct_sql

        def select_and_tail(sql: str) -> str:
            start = sql.index("\nSELECT ")
            return sql[start : sql.index("\n", start + 1)] + sql[sql.index("\nWHERE ") :]

        # Facade WHERE adds the flow filter that direct_sql resolves from the file/header.
        assert select_and_tail(direct_sql).replace("flow = 'exports' AND ", "") == select_and_tail(odd_sql).replace(
            "flow = 'exports' AND ", ""
        )
        assert f"LIMIT {validation['limit']};" in odd_sql


def test_mof_tw_warnings_cover_trade_pitfalls() -> None:
    tables = _tables()
    for table_id in ("partner_trade", "hs_section_major_partners"):
        warnings = "\n".join(tables[table_id]["warnings"])
        assert "month IS NULL" in warnings
        assert "double counts" in warnings
    for table_id in FILES:
        warnings = "\n".join(tables[table_id]["warnings"])
        assert "Big5" in warnings
        assert "encodings extension" in warnings
        assert "總計" in warnings
    assert "cepii.baci" in "\n".join(tables["partner_trade"]["warnings"])
    assert "thousands separators" in "\n".join(tables["partner_trade_1981_2000"]["warnings"])
    assert "南斯拉夫" in "\n".join(tables["partner_trade_1981_2000"]["warnings"])
    hs_warnings = "\n".join(tables["hs_section_major_partners"]["warnings"])
    assert hs_warnings.startswith("Slow:")
    assert "ROC calendar" in hs_warnings
    assert "full-width dash" in hs_warnings
