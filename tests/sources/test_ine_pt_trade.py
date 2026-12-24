from __future__ import annotations

import json
import re
from pathlib import Path

import duckdb

from odd.registry import load_registry

ROW_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "ine_pt.trade"
NAMESPACE = "odd.ine_pt_trade.latest"
API = "https://www.ine.pt/ine/json_indicador/pindica.jsp?op=2&varcd={}&Dim1=T&lang=EN"
# table id -> (exports indicator, imports indicator)
INDICATORS = {
    "goods_bec_partner_annual": ("0000012", "0000008"),
    "goods_partner_annual_1974": ("0007675", "0007674"),
}
COLUMNS = {
    "goods_bec_partner_annual": ["flow", "year", "partner", "partner_name", "bec", "bec_name", "value_eur"],
    "goods_partner_annual_1974": ["flow", "year", "partner", "partner_name", "value_eur"],
}
VALIDATION_FILTERS = {
    "goods_bec_partner_annual": (
        "WHERE flow = 'exports' AND partner = 'MUNDO' AND bec = 'T' AND year IN (1993, 2010, 2025)",
        "ORDER BY year",
        ["year"],
        3,
    ),
    "goods_partner_annual_1974": (
        "WHERE flow = 'imports' AND partner IN ('ES', 'MUNDO') AND year IN (1974, 2025)",
        "ORDER BY year, partner",
        ["year", "partner"],
        4,
    ),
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


def _local_facade_sql(table_id: str, json_paths: dict[str, Path]) -> str:
    """Rewrite the discovery path so its remote read_json reads local files instead."""
    path = _discovery_rows()[table_id][2]
    for indicator, local in json_paths.items():
        url = f"'{API.format(indicator)}'"
        assert url in path
        path = path.replace(url, f"'{local}'")
    return path


def _ine_json(indicator: str, title: str, dados: dict[str, list[dict]]) -> str:
    """Shape of one INE Database API response: a one-element array with a Dados period map."""
    return json.dumps(
        [
            {
                "IndicadorCod": indicator,
                "IndicadorDsg": title,
                "MetaInfUrl": f"https://www.ine.pt/bddXplorer/htdocs/minfo.jsp?var_cd={indicator}&lingua=EN",
                "DataExtracao": "2026-12-19T10:00:00.000+00:00",
                "DataUltimoAtualizacao": "2026-08-07",
                "UltimoPref": "2025",
                "Dados": dados,
            }
        ]
    )


def test_ine_pt_trade_is_a_keyless_cc_by_json_api_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["authority"].startswith("Statistics Portugal (Instituto Nacional de Estatística, INE)")
    assert "pindica.jsp" in source["authority"]
    assert source["license_url"] == "https://www.ine.pt/xportal/xmain?INST=3585857&xlang=en&xpgid=ine_cont_inst&xpid=INE"
    assert source["attribution"].startswith("Source: Instituto Nacional de Estatística – Portugal (Statistics Portugal)")
    assert "CC BY 4.0" in source["attribution"]
    for indicator in ("0000012", "0000008", "0007675", "0007674"):
        assert indicator in source["attribution"]
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["release"]["latest"]["url"] == API.format("0000012")
    assert source["discovery"]["namespace"] == NAMESPACE
    assert list(_tables()) == list(INDICATORS)
    for legacy_field in ("duckdb", "description", "homepage", "ai", "tags", "topics", "auth"):
        assert legacy_field not in source


def test_ine_pt_trade_tables_are_table_first() -> None:
    for table_id, table in _tables().items():
        assert table["ref"] == f"{NAMESPACE}.{table_id}"
        assert list(table["columns_hint"]) == COLUMNS[table_id]
        assert table["rows_basis"] == "full"
        assert ROW_DATE.fullmatch(table["rows_as_of"])
        assert table["ask_for"]
        assert any("flow" in item for item in table["ask_for"])
        assert any("MUNDO" in item for item in table["ask_for"])
        warnings = "\n".join(table["warnings"])
        assert "Smoke sample on 2026-12-19" in warnings
        assert "Reader:" in warnings
        assert "read_json(format = 'array')" in warnings
        assert "never sum all partners" in warnings
        assert "2026-08-07" in warnings
    assert _tables()["goods_bec_partner_annual"]["rows_estimate"] > 0
    assert _tables()["goods_partner_annual_1974"]["rows_estimate"] > 0


def test_ine_pt_trade_validation_pairs_match() -> None:
    for table_id, table in _tables().items():
        [validation] = table["validations"]
        where, order_by, order_by_list, limit = VALIDATION_FILTERS[table_id]
        _, imports_indicator = INDICATORS[table_id]
        exports_indicator, _ = INDICATORS[table_id]

        assert validation["id"] == table["ref"]
        assert validation["release"] == "latest"
        assert validation["source_release_floats"] is True
        assert validation["compare"] == "exact"
        assert validation["order_by"] == order_by_list
        assert validation["limit"] == limit
        direct_sql = validation["direct_sql"]
        assert direct_sql.startswith("INSTALL httpfs; LOAD httpfs;")
        # Each direct pair reads exactly the one indicator its flow filter needs.
        expected_indicator = exports_indicator if "'exports'" in direct_sql else imports_indicator
        assert f"'{API.format(expected_indicator)}'" in direct_sql
        assert "format = 'array', maximum_object_size = 200000000" in direct_sql
        assert "'Dados': 'MAP(VARCHAR, STRUCT(" in direct_sql
        assert "TRY_CAST(r.valor AS BIGINT) AS value_eur" in direct_sql
        assert f"FROM {table['ref']}" in validation["odd_sql"]
        assert "read_json" not in validation["odd_sql"]
        assert "httpfs" not in validation["odd_sql"]
        assert where in validation["odd_sql"]
        assert order_by in validation["odd_sql"]
        assert f"LIMIT {limit}" in validation["odd_sql"]
        assert order_by in direct_sql
        assert f"LIMIT {limit}" in direct_sql


def test_ine_pt_discovery_is_safe_source_controlled_sql() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]

    assert not set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower())) & BLOCKED_TOKENS
    assert discover_sql.count(";") == 1

    rows = _discovery_rows()
    assert list(rows) == list(INDICATORS)
    for table_id, (name, reader, path) in rows.items():
        assert reader == "sql"
        assert ";" not in path
        assert not set(re.findall(r"[A-Za-z0-9_]+", path.lower())) & BLOCKED_TOKENS
        for indicator in INDICATORS[table_id]:
            assert f"'{API.format(indicator)}'" in path
        assert path.count("read_json(") == 2
        assert path.count("UNION ALL") == 1
        assert "'exports' AS flow" in path and "'imports' AS flow" in path
        assert "format = 'array', maximum_object_size = 200000000" in path
        assert "CAST(period AS INTEGER) AS year" in path
        assert "TRY_CAST(r.valor AS BIGINT) AS value_eur" in path
        assert path.lstrip().startswith(f"SELECT {', '.join(COLUMNS[table_id])} FROM (")


def test_ine_pt_bec_facade_unnests_both_flows_from_the_period_map(tmp_path: Path) -> None:
    # Dados maps each year to a list of partner x BEC cells; valor is a numeric string,
    # '-' cells carry no valor at all (confidential / not applicable).
    exports = tmp_path / "exports.json"
    exports.write_text(
        _ine_json(
            "0000012",
            "Exports (€) of goods by Place of destination and Type of goods (BEC); Annual",
            {
                "1993": [
                    {"geocod": "MUNDO", "geodsg": "World", "dim_3": "T", "dim_3_t": "Total", "ind_string": "13084856889", "valor": "13084856889"},
                    {"geocod": "002", "geodsg": "Belgium and Luxembourg", "dim_3": "11", "dim_3_t": "Primary", "ind_string": "-"},
                ],
                "2025": [
                    {"geocod": "MUNDO", "geodsg": "World", "dim_3": "T", "dim_3_t": "Total", "ind_string": "78967555231", "valor": "78967555231"},
                    {"geocod": "GB", "geodsg": "United Kingdom", "dim_3": "T", "dim_3_t": "Total", "ind_string": "0", "valor": "0"},
                ],
            },
        ),
        encoding="utf-8",
    )
    imports = tmp_path / "imports.json"
    imports.write_text(
        _ine_json(
            "0000008",
            "Imports (€) of goods by Place of source and Type of goods (BEC); Annual",
            {
                "2025": [
                    {"geocod": "ES", "geodsg": "Spain", "dim_3": "3", "dim_3_t": "Fuels and lubricants", "ind_string": "1234567", "valor": "1234567"},
                ],
            },
        ),
        encoding="utf-8",
    )

    result = duckdb.connect().execute(
        f"SELECT * FROM ({_local_facade_sql('goods_bec_partner_annual', {'0000012': exports, '0000008': imports})}) "
        "ORDER BY flow, year, partner, bec"
    )

    assert [d[0] for d in result.description] == COLUMNS["goods_bec_partner_annual"]
    assert [d[1] for d in result.description] == ["VARCHAR", "INTEGER", "VARCHAR", "VARCHAR", "VARCHAR", "VARCHAR", "BIGINT"]
    assert result.fetchall() == [
        ("exports", 1993, "002", "Belgium and Luxembourg", "11", "Primary", None),
        ("exports", 1993, "MUNDO", "World", "T", "Total", 13084856889),
        ("exports", 2025, "GB", "United Kingdom", "T", "Total", 0),
        ("exports", 2025, "MUNDO", "World", "T", "Total", 78967555231),
        ("imports", 2025, "ES", "Spain", "3", "Fuels and lubricants", 1234567),
    ]


def test_ine_pt_1974_facade_has_no_bec_dimension(tmp_path: Path) -> None:
    exports = tmp_path / "exports.json"
    exports.write_text(
        _ine_json(
            "0007675",
            "Exports (Series since 1974 - €) of goods by Place of destination; Annual",
            {
                "1974": [
                    {"geocod": "MUNDO", "geodsg": "World", "ind_string": "935436785", "valor": "935436785"},
                    {"geocod": "KZ", "geodsg": "Kazakhstan", "ind_string": "-"},
                ],
            },
        ),
        encoding="utf-8",
    )
    imports = tmp_path / "imports.json"
    imports.write_text(
        _ine_json(
            "0007674",
            "Imports (Series since 1974 - €) of goods by Place of source; Annual",
            {
                "1974": [
                    {"geocod": "ES", "geodsg": "Spain", "ind_string": "26760956", "valor": "26760956"},
                    {"geocod": "MUNDO", "geodsg": "World", "ind_string": "589055065", "valor": "589055065"},
                ],
                "2025": [
                    {"geocod": "ES", "geodsg": "Spain", "ind_string": "36793117977", "valor": "36793117977"},
                    {"geocod": "MUNDO", "geodsg": "World", "ind_string": "112073078781", "valor": "112073078781"},
                    {"geocod": "002", "geodsg": "Belgium and Luxembourg", "ind_string": "x"},
                ],
            },
        ),
        encoding="utf-8",
    )

    result = duckdb.connect().execute(
        f"SELECT * FROM ({_local_facade_sql('goods_partner_annual_1974', {'0007675': exports, '0007674': imports})}) "
        "ORDER BY flow, year, partner"
    )

    assert [d[0] for d in result.description] == COLUMNS["goods_partner_annual_1974"]
    assert [d[1] for d in result.description] == ["VARCHAR", "INTEGER", "VARCHAR", "VARCHAR", "BIGINT"]
    assert result.fetchall() == [
        ("exports", 1974, "KZ", "Kazakhstan", None),
        ("exports", 1974, "MUNDO", "World", 935436785),
        ("imports", 1974, "ES", "Spain", 26760956),
        ("imports", 1974, "MUNDO", "World", 589055065),
        ("imports", 2025, "002", "Belgium and Luxembourg", None),
        ("imports", 2025, "ES", "Spain", 36793117977),
        ("imports", 2025, "MUNDO", "World", 112073078781),
    ]


def test_ine_pt_trade_hints_explain_bec_levels_partners_and_nulls() -> None:
    tables = _tables()

    bec = tables["goods_bec_partner_annual"]
    assert "'T' total" in bec["columns_hint"]["bec"]
    assert "Section '7' has no subdivisions" in bec["columns_hint"]["bec"]
    for code in ("'MUNDO'", "'INTRA'", "'EXTRA'", "'EFTA'", "'OPEP'", "'PALOP'", "'002'", "'062'", "'975'", "'976'"):
        assert code in bec["columns_hint"]["partner"]
    assert "XU" in bec["columns_hint"]["partner"] and "XI" in bec["columns_hint"]["partner"]
    assert "NULL where INE prints '-'" in bec["columns_hint"]["value_eur"]
    bec_warnings = "\n".join(bec["warnings"])
    assert "BEC is hierarchical" in bec_warnings
    assert "length(bec) = 1 also matches 'T'" in bec_warnings
    assert "GB + XU + XI" in bec_warnings
    assert "maximum_object_size = 200000000" in bec_warnings
    assert "1,000,000-cell" in bec_warnings
    assert "eurostat.comext.ds-045409" in bec_warnings
    assert "cepii.baci" in bec_warnings
    assert "statistik_at.trade" in bec_warnings

    series = tables["goods_partner_annual_1974"]
    assert "escudo" in series["columns_hint"]["value_eur"]
    assert "1974-2025" in series["columns_hint"]["year"]
    series_warnings = "\n".join(series["warnings"])
    assert "1974-1992" in series_warnings
    assert "goods_bec_partner_annual bec = 'T'" in series_warnings
    assert "52 years" in series_warnings
    assert "census.foreign-trade" in series_warnings
