from __future__ import annotations

import json
import re
from pathlib import Path

import duckdb

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "ine_pt.crime"
NAMESPACE = "odd.ine_pt_crime.latest"
API = "https://www.ine.pt/ine/json_indicador/pindica.jsp?op=2&varcd={}&Dim1=T&lang=EN"
# table id -> (indicator, value column, value DuckDB type)
TABLES = {
    "registered_crimes_nuts2024": ("0012261", "crimes", "BIGINT"),
    "registered_crimes_nuts2013": ("0008073", "crimes", "BIGINT"),
    "crime_rate_nuts2024": ("0012260", "rate_permille", "DOUBLE"),
}
ROWS = {
    "registered_crimes_nuts2024": 27760,
    "registered_crimes_nuts2013": 66048,
    "crime_rate_nuts2024": 12145,
}
VALIDATION_FILTERS = {
    "registered_crimes_nuts2024": (
        "WHERE geo = '1A01106' AND crime IN ('T', '111', '12194', '2831_2832')",
        "ORDER BY year, crime",
        ["year", "crime"],
        20,
    ),
    "registered_crimes_nuts2013": (
        "WHERE geo = 'PT' AND crime = 'T' AND year IN (2011, 2016, 2022)",
        "ORDER BY year",
        ["year"],
        3,
    ),
    "crime_rate_nuts2024": (
        "WHERE geo IN ('PT', '1A01106') AND crime = 'T' AND year IN (2021, 2025)",
        "ORDER BY year, geo",
        ["year", "geo"],
        4,
    ),
}
BLOCKED_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
    "getvariable", "current_setting", "duckdb_settings", "duckdb_secrets",
}
DADOS_STRUCT = (
    "STRUCT(geocod VARCHAR, geodsg VARCHAR, dim_3 VARCHAR, dim_3_t VARCHAR, ind_string VARCHAR, "
    "valor VARCHAR, sinal_conv VARCHAR, sinal_conv_desc VARCHAR)[]"
)


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _tables() -> dict[str, dict]:
    return {table["id"]: table for table in _source()["tables"]}


def _columns(table_id: str) -> list[str]:
    return ["year", "geo", "geo_name", "crime", "crime_name", TABLES[table_id][1], "flag"]


def _discovery_rows() -> dict[str, tuple]:
    discover_sql = _source()["discovery"]["discover_sql"]
    rows = duckdb.connect().execute(discover_sql.rstrip().rstrip(";")).fetchall()
    return {row[0]: row for row in rows}


def _local_facade_sql(table_id: str, local: Path) -> str:
    """Rewrite the discovery path so its remote read_json reads a local file instead."""
    path = _discovery_rows()[table_id][2]
    url = f"'{API.format(TABLES[table_id][0])}'"
    assert url in path
    return path.replace(url, f"'{local}'")


def _ine_json(indicator: str, title: str, dados: dict[str, list[dict]]) -> str:
    """Shape of one INE Database API response: a one-element array with a Dados period map."""
    return json.dumps(
        [
            {
                "IndicadorCod": indicator,
                "IndicadorDsg": title,
                "MetaInfUrl": f"https://www.ine.pt/bddXplorer/htdocs/minfo.jsp?var_cd={indicator}&lingua=EN",
                "DataExtracao": "2026-12-19T10:00:00.000+00:00",
                "DataUltimoAtualizacao": "2026-03-31",
                "UltimoPref": "2025",
                "Dados": dados,
            }
        ],
        ensure_ascii=False,
    )


def test_ine_pt_crime_is_a_keyless_cc_by_json_api_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["authority"].startswith("Statistics Portugal (Instituto Nacional de Estatística, INE)")
    assert "Directorate General for Justice Policy" in source["authority"]
    assert "pindica.jsp" in source["authority"]
    assert source["license_url"] == "https://www.ine.pt/xportal/xmain?INST=3585857&xlang=en&xpgid=ine_cont_inst&xpid=INE"
    assert source["attribution"].startswith("Source: Instituto Nacional de Estatística – Portugal (Statistics Portugal)")
    assert "CC BY 4.0" in source["attribution"]
    for indicator, _, _ in TABLES.values():
        assert indicator in source["attribution"]
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["release"]["latest"]["url"] == API.format("0012261")
    assert source["discovery"]["namespace"] == NAMESPACE
    assert list(_tables()) == list(TABLES)
    for legacy_field in ("duckdb", "description", "homepage", "ai", "tags", "topics", "auth"):
        assert legacy_field not in source


def test_ine_pt_crime_tables_are_table_first() -> None:
    for table_id, table in _tables().items():
        assert table["ref"] == f"{NAMESPACE}.{table_id}"
        assert list(table["columns_hint"]) == _columns(table_id)
        assert table["rows_estimate"] == ROWS[table_id]
        assert table["rows_basis"] == "full"
        assert table["rows_as_of"] == "2026-12-19"
        assert table["ask_for"]
        assert any("territory" in item for item in table["ask_for"])
        assert any("year" in item for item in table["ask_for"])
        warnings = "\n".join(table["warnings"])
        assert "Smoke sample on 2026-12-19" in warnings
        assert "Reader:" in warnings
        assert "read_json(format = 'array')" in warnings
        assert "maximum_object_size = 200000000" in warnings
        assert "length(geo)" in warnings
        assert "access date" in warnings
        assert "Zero vs NULL" in warnings
        assert "'x'" in table["columns_hint"]["flag"] or "'…'" in table["columns_hint"]["flag"]


def test_ine_pt_crime_validation_pairs_match() -> None:
    for table_id, table in _tables().items():
        [validation] = table["validations"]
        where, order_by, order_by_list, limit = VALIDATION_FILTERS[table_id]
        indicator, value_column, value_type = TABLES[table_id]

        assert validation["id"] == table["ref"]
        assert validation["release"] == "latest"
        assert validation["source_release_floats"] is True
        assert validation["compare"] == "exact"
        assert validation["order_by"] == order_by_list
        assert validation["limit"] == limit
        direct_sql = validation["direct_sql"]
        assert direct_sql.startswith("INSTALL httpfs; LOAD httpfs;")
        assert f"'{API.format(indicator)}'" in direct_sql
        assert direct_sql.count("read_json(") == 1
        assert "format = 'array', maximum_object_size = 200000000" in direct_sql
        assert f"'Dados': 'MAP(VARCHAR, {DADOS_STRUCT})'" in direct_sql
        assert f"TRY_CAST(r.valor AS {value_type}) AS {value_column}" in direct_sql
        assert f"FROM {table['ref']}" in validation["odd_sql"]
        assert "read_json" not in validation["odd_sql"]
        assert "httpfs" not in validation["odd_sql"]
        assert where in validation["odd_sql"]
        assert order_by in validation["odd_sql"]
        assert f"LIMIT {limit}" in validation["odd_sql"]
        assert order_by in direct_sql
        assert f"LIMIT {limit}" in direct_sql


def test_ine_pt_crime_discovery_is_safe_source_controlled_sql() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]

    assert not set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower())) & BLOCKED_TOKENS
    assert discover_sql.count(";") == 1

    rows = _discovery_rows()
    assert list(rows) == list(TABLES)
    for table_id, (name, reader, path) in rows.items():
        indicator, value_column, value_type = TABLES[table_id]
        assert reader == "sql"
        assert ";" not in path
        assert not set(re.findall(r"[A-Za-z0-9_]+", path.lower())) & BLOCKED_TOKENS
        assert f"'{API.format(indicator)}'" in path
        assert path.count("read_json(") == 1
        assert "format = 'array', maximum_object_size = 200000000" in path
        assert f"'Dados': 'MAP(VARCHAR, {DADOS_STRUCT})'" in path
        assert path.lstrip().startswith("SELECT CAST(period AS INTEGER) AS year, r.geocod AS geo, r.geodsg AS geo_name, ")
        assert f"TRY_CAST(r.valor AS {value_type}) AS {value_column}, r.sinal_conv AS flag" in path


def test_ine_pt_crime_counts_facade_unnests_years_and_keeps_withheld_cells_null(tmp_path: Path) -> None:
    # Dados maps each year to a list of territory x category cells; valor is a numeric
    # string that is absent when INE prints a convention sign ('x' not available,
    # '…' confidential) in ind_string / sinal_conv.
    local = tmp_path / "0012261.json"
    local.write_text(
        _ine_json(
            "0012261",
            "Registered crimes (No.) for police forces by Geographic localization (NUTS - 2024) and Category of crime; Annual",
            {
                "2021": [
                    {"geocod": "PT", "geodsg": "Portugal", "dim_3": "T", "dim_3_t": "Total", "ind_string": "301394", "valor": "301394"},
                    {"geocod": "1A01106", "geodsg": "Lisboa", "dim_3": "111", "dim_3_t": "Crimes of voluntary manslaughter", "ind_string": "10", "valor": "10"},
                    {"geocod": "1500805", "geodsg": "Faro", "dim_3": "10", "dim_3_t": "Crimes against pet animals", "ind_string": "…", "sinal_conv": "…", "sinal_conv_desc": "Confidential data"},
                ],
                "2025": [
                    {"geocod": "PT", "geodsg": "Portugal", "dim_3": "T", "dim_3_t": "Total", "ind_string": "365802", "valor": "365802"},
                    {"geocod": "1A01106", "geodsg": "Lisboa", "dim_3": "2831_2832", "dim_3_t": "Theft of motor vehicle and theft in a motor vehicle", "ind_string": "2979", "valor": "2979"},
                    {"geocod": "11A1312", "geodsg": "Porto", "dim_3": "646", "dim_3_t": "Driving without legal documentation", "ind_string": "x", "sinal_conv": "x", "sinal_conv_desc": "Not available"},
                    {"geocod": "200", "geodsg": "Região Autónoma dos Açores", "dim_3": "111", "dim_3_t": "Crimes of voluntary manslaughter", "ind_string": "0", "valor": "0"},
                ],
            },
        ),
        encoding="utf-8",
    )

    result = duckdb.connect().execute(
        f"SELECT * FROM ({_local_facade_sql('registered_crimes_nuts2024', local)}) ORDER BY year, geo, crime"
    )

    assert [d[0] for d in result.description] == _columns("registered_crimes_nuts2024")
    assert [d[1] for d in result.description] == ["INTEGER", "VARCHAR", "VARCHAR", "VARCHAR", "VARCHAR", "BIGINT", "VARCHAR"]
    assert result.fetchall() == [
        (2021, "1500805", "Faro", "10", "Crimes against pet animals", None, "…"),
        (2021, "1A01106", "Lisboa", "111", "Crimes of voluntary manslaughter", 10, None),
        (2021, "PT", "Portugal", "T", "Total", 301394, None),
        (2025, "11A1312", "Porto", "646", "Driving without legal documentation", None, "x"),
        (2025, "1A01106", "Lisboa", "2831_2832", "Theft of motor vehicle and theft in a motor vehicle", 2979, None),
        (2025, "200", "Região Autónoma dos Açores", "111", "Crimes of voluntary manslaughter", 0, None),
        (2025, "PT", "Portugal", "T", "Total", 365802, None),
    ]


def test_ine_pt_crime_nuts2013_facade_reads_the_historic_indicator(tmp_path: Path) -> None:
    local = tmp_path / "0008073.json"
    local.write_text(
        _ine_json(
            "0008073",
            "Registered crimes (No.) by the police authorities by Geographic localization (NUTS - 2013) and Category of crime; Annual",
            {
                "2011": [
                    {"geocod": "PT", "geodsg": "Portugal", "dim_3": "T", "dim_3_t": "Total", "ind_string": "415325", "valor": "415325"},
                    {"geocod": "1701106", "geodsg": "Lisboa", "dim_3": "T", "dim_3_t": "Total", "ind_string": "36170", "valor": "36170"},
                ],
                "2022": [
                    {"geocod": "PT", "geodsg": "Portugal", "dim_3": "T", "dim_3_t": "Total", "ind_string": "343845", "valor": "343845"},
                ],
            },
        ),
        encoding="utf-8",
    )

    result = duckdb.connect().execute(
        f"SELECT * FROM ({_local_facade_sql('registered_crimes_nuts2013', local)}) ORDER BY year, geo"
    )

    assert [d[0] for d in result.description] == _columns("registered_crimes_nuts2013")
    assert [d[1] for d in result.description] == ["INTEGER", "VARCHAR", "VARCHAR", "VARCHAR", "VARCHAR", "BIGINT", "VARCHAR"]
    assert result.fetchall() == [
        (2011, "1701106", "Lisboa", "T", "Total", 36170, None),
        (2011, "PT", "Portugal", "T", "Total", 415325, None),
        (2022, "PT", "Portugal", "T", "Total", 343845, None),
    ]


def test_ine_pt_crime_rate_facade_casts_dot_decimal_valor_to_double(tmp_path: Path) -> None:
    # The rate indicator serves valor with a dot decimal ('28.4') while ind_string keeps
    # the Portuguese comma ('28,4'); 'o' marks a rate below half the unit.
    local = tmp_path / "0012260.json"
    local.write_text(
        _ine_json(
            "0012260",
            "Crime rate (‰) by Geographic localization (NUTS - 2024) and Category of crime; Annual",
            {
                "2021": [
                    {"geocod": "PT", "geodsg": "Portugal", "dim_3": "T", "dim_3_t": "Overall total", "ind_string": "28,4", "valor": "28.4"},
                    {"geocod": "1A01106", "geodsg": "Lisboa", "dim_3": "T", "dim_3_t": "Overall total", "ind_string": "42,8", "valor": "42.8"},
                ],
                "2025": [
                    {"geocod": "PT", "geodsg": "Portugal", "dim_3": "T", "dim_3_t": "Overall total", "ind_string": "32,0", "valor": "32.0"},
                    {"geocod": "1A01106", "geodsg": "Lisboa", "dim_3": "6", "dim_3_t": "Crimes against patrimony", "ind_string": "30,0", "valor": "30.0"},
                    {"geocod": "1C20205", "geodsg": "Barrancos", "dim_3": "4", "dim_3_t": "Driving a motor vehicle with a blood alcohol equal or above 1,2 g/l", "ind_string": "o", "sinal_conv": "o", "sinal_conv_desc": "Less than half of the unit used"},
                    {"geocod": "1C20205", "geodsg": "Barrancos", "dim_3": "1", "dim_3_t": "Crimes of assault", "ind_string": "…", "sinal_conv": "…", "sinal_conv_desc": "Confidential data"},
                ],
            },
        ),
        encoding="utf-8",
    )

    result = duckdb.connect().execute(
        f"SELECT * FROM ({_local_facade_sql('crime_rate_nuts2024', local)}) ORDER BY year, geo, crime"
    )

    assert [d[0] for d in result.description] == _columns("crime_rate_nuts2024")
    assert [d[1] for d in result.description] == ["INTEGER", "VARCHAR", "VARCHAR", "VARCHAR", "VARCHAR", "DOUBLE", "VARCHAR"]
    assert result.fetchall() == [
        (2021, "1A01106", "Lisboa", "T", "Overall total", 42.8, None),
        (2021, "PT", "Portugal", "T", "Overall total", 28.4, None),
        (2025, "1A01106", "Lisboa", "6", "Crimes against patrimony", 30.0, None),
        (2025, "1C20205", "Barrancos", "1", "Crimes of assault", None, "…"),
        (2025, "1C20205", "Barrancos", "4", "Driving a motor vehicle with a blood alcohol equal or above 1,2 g/l", None, "o"),
        (2025, "PT", "Portugal", "T", "Overall total", 32.0, None),
    ]


def test_ine_pt_crime_hints_explain_hierarchies_geography_versions_and_rate_codes() -> None:
    tables = _tables()

    counts = tables["registered_crimes_nuts2024"]
    for code in ("'PT'", "'1A01106'", "'11A1312'", "'1500805'", "'1A'", "'1B'", "'1D'", "'19'"):
        assert code in counts["columns_hint"]["geo"]
    assert "length(geo) = 7" in counts["columns_hint"]["geo"]
    for code in ("'T'", "'111'", "'12194'", "'28211_2840'", "'2831_2832'", "'41682'", "'646'", "'10'"):
        assert code in counts["columns_hint"]["crime"]
    assert "sum to 'T'" in counts["columns_hint"]["crime"]
    counts_warnings = "\n".join(counts["warnings"])
    assert "nested" in counts_warnings
    assert "338,750" in counts_warnings and "365,802" in counts_warnings
    assert "'1701106'" in counts_warnings and "'1A01106'" in counts_warnings
    assert "2831_2832" in counts_warnings and "2024" in counts_warnings
    assert "istat.crime" in counts_warnings
    assert "cbs.crime" in counts_warnings
    assert "police_uk.street_crimes" in counts_warnings
    assert "ine.convictions" in counts_warnings

    historic = tables["registered_crimes_nuts2013"]
    assert "2011-2022" in historic["columns_hint"]["year"]
    assert "'1701106'" in historic["columns_hint"]["geo"]
    assert "'17'" in historic["columns_hint"]["geo"]
    historic_warnings = "\n".join(historic["warnings"])
    assert "Closed series" in historic_warnings
    assert "301,394" in historic_warnings and "343,845" in historic_warnings
    assert "415,325" in historic_warnings
    assert "geo_name + year" in historic_warnings

    rate = tables["crime_rate_nuts2024"]
    assert "NOT the ones used in the count tables" in rate["columns_hint"]["crime"]
    assert "per 1,000" in rate["columns_hint"]["rate_permille"]
    assert "DOUBLE" in rate["columns_hint"]["rate_permille"]
    assert "'o'" in rate["columns_hint"]["flag"]
    rate_warnings = "\n".join(rate["warnings"])
    assert "never SUM" in rate_warnings
    assert "not a partition of 'T'" in rate_warnings
    assert "crime_name" in rate_warnings
    assert "28.4" in rate_warnings and "32.0" in rate_warnings
