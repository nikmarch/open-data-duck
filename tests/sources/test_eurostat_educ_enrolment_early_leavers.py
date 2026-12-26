from __future__ import annotations

import json
import re
from pathlib import Path

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "eurostat.educ.enrolment-early-leavers"
NAMESPACE = "odd.eurostat_educ.latest"
API = "https://ec.europa.eu/eurostat/api/dissemination/sdmx/2.1/data"
TABLES = {
    "tertiary_enrolment": {
        "url": (
            f"{API}/educ_uoe_enrt01/A.NR.TOTAL.TOT_SEC.T.ED5-8+ED6+ED7+ED8.DE+FR+PL+ES"
            "?startPeriod=2023&endPeriod=2023&format=SDMX-CSV"
        ),
        # educ_uoe_enrt01 key order is freq.unit.worktime.sector.sex.isced11.geo
        "columns": {
            "dataflow": "VARCHAR",
            "last_updated": "VARCHAR",
            "freq": "VARCHAR",
            "unit": "VARCHAR",
            "worktime": "VARCHAR",
            "sector": "VARCHAR",
            "sex": "VARCHAR",
            "isced11": "VARCHAR",
            "geo": "VARCHAR",
            "time_period": "VARCHAR",
            "obs_value": "DOUBLE",
            "obs_flag": "VARCHAR",
            "conf_status": "VARCHAR",
        },
        "order_by": ["geo", "isced11"],
        "limit": 16,
        "key_order": "freq.unit.worktime.sector.sex.isced11.geo",
        "smoke": "DE 3336119 / 1989871 / 1129883 / 205302",
    },
    "early_leavers": {
        "url": (
            f"{API}/edat_lfse_14/A.T.POP.Y18-24.PC.EU27_2020+DE+FR+ES+IT"
            "?startPeriod=2024&endPeriod=2024&format=SDMX-CSV"
        ),
        # edat_lfse_14 key order is freq.sex.wstatus.age.unit.geo
        "columns": {
            "dataflow": "VARCHAR",
            "last_updated": "VARCHAR",
            "freq": "VARCHAR",
            "sex": "VARCHAR",
            "wstatus": "VARCHAR",
            "age": "VARCHAR",
            "unit": "VARCHAR",
            "geo": "VARCHAR",
            "time_period": "VARCHAR",
            "obs_value": "DOUBLE",
            "obs_flag": "VARCHAR",
            "conf_status": "VARCHAR",
        },
        "order_by": ["geo"],
        "limit": 5,
        "key_order": "freq.sex.wstatus.age.unit.geo",
        "smoke": "DE 13.5 (b), ES 13.0 (d), EU27_2020 9.6, FR 7.9 (bd), IT 9.8",
    },
}
BLOCKED_SQL_TOKENS = {
    "alter", "attach", "call", "checkpoint", "copy", "create", "delete", "detach", "drop",
    "export", "import", "insert", "install", "load", "pragma", "reset", "set", "update", "vacuum",
}


def _load_source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _tables() -> dict[str, dict]:
    return {table["id"]: table for table in _load_source()["tables"]}


def test_educ_declares_two_bounded_sdmx_csv_facades() -> None:
    source = _load_source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["categories"] == ["education"]
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["license_url"] == "https://ec.europa.eu/eurostat/en/help/copyright-notice"
    assert "educ_uoe_enrt01" in source["attribution"]
    assert "edat_lfse_14" in source["attribution"]
    assert "CC BY 4.0" in source["attribution"]
    assert "UOE" in source["authority"]
    assert "Labour Force Survey" in source["authority"]
    assert source["release"]["latest"]["method"] == "static-sdmx-api-csv-sample"
    assert source["release"]["latest"]["url"] == TABLES["tertiary_enrolment"]["url"]
    assert source["discovery"]["namespace"] == NAMESPACE
    tables = _tables()
    assert list(tables) == list(TABLES)
    for table_id, table in tables.items():
        assert table["ref"] == f"{NAMESPACE}.{table_id}"
        assert table["rows_basis"] == "sample"
        assert table["rows_estimate"] == TABLES[table_id]["limit"]


def test_educ_validation_pairs_match() -> None:
    for table_id, table in _tables().items():
        expected = TABLES[table_id]
        validation = table["validations"][0]
        ref = f"{NAMESPACE}.{table_id}"

        assert validation["id"] == ref
        assert validation["release"] == "latest"
        assert validation["compare"] == "exact"
        assert validation["order_by"] == expected["order_by"]
        assert validation["limit"] == expected["limit"]
        assert f"read_csv_auto('{expected['url']}'" in validation["direct_sql"]
        assert f"FROM {ref}" in validation["odd_sql"]
        assert "httpfs" not in validation["odd_sql"]
        columns_literal = ", ".join(f"'{c}': '{t}'" for c, t in expected["columns"].items())
        assert f"columns = {{{columns_literal}}}" in validation["direct_sql"]

        def _select_list(sql: str) -> str:
            return sql[sql.index("SELECT") : sql.index("FROM")]

        assert _select_list(validation["direct_sql"]) == _select_list(validation["odd_sql"])
        order = ", ".join(expected["order_by"])
        assert f"ORDER BY {order}" in validation["direct_sql"]
        assert f"ORDER BY {order}" in validation["odd_sql"]
        assert f"LIMIT {expected['limit']};" in validation["direct_sql"]
        assert f"LIMIT {expected['limit']};" in validation["odd_sql"]


def test_educ_discovery_rows_type_codes_as_text() -> None:
    discover_sql = _load_source()["discovery"]["discover_sql"]

    assert discover_sql.count(";") == 1
    assert discover_sql.count("UNION ALL") == 1
    options = [json.loads(m) for m in re.findall(r"'(\{.*\})' AS reader_options", discover_sql)]
    assert len(options) == 2
    for (table_id, expected), opts in zip(TABLES.items(), options):
        assert f"'{table_id}' AS name" in discover_sql
        assert f"'{expected['url']}' AS path" in discover_sql
        assert opts == {"header": True, "columns": expected["columns"]}
        # Both annual tables sniff TIME_PERIOD as BIGINT and a single-value sex
        # column (T) as BOOLEAN; both facades pin them to VARCHAR.
        assert opts["columns"]["time_period"] == "VARCHAR"
        assert opts["columns"]["sex"] == "VARCHAR"
    assert discover_sql.count("'read_csv_auto' AS reader") == 2


def test_educ_discover_sql_avoids_blocked_tokens() -> None:
    """The native source-SQL validator tokenizes on non-alphanumerics without
    respecting string literals, so names like last_update would trip 'update'."""
    discover_sql = _load_source()["discovery"]["discover_sql"]
    tokens = set(re.findall(r"[A-Za-z0-9]+", discover_sql.lower()))
    assert not tokens & BLOCKED_SQL_TOKENS


def test_educ_columns_hint_cover_facade_columns() -> None:
    for table_id, table in _tables().items():
        columns_hint = table["columns_hint"]
        assert list(columns_hint) == list(TABLES[table_id]["columns"])
        assert all(isinstance(value, str) and value for value in columns_hint.values())
        assert "BOOLEAN" in columns_hint["sex"]
    hints = _tables()
    isced_hint = hints["tertiary_enrolment"]["columns_hint"]["isced11"]
    for code in ("ED5-8", "ED5", "ED6", "ED7", "ED8", "ED64", "ED65"):
        assert code in isced_hint
    for column, codes in (
        ("worktime", ("TOTAL", "FT", "PT", "TOT_FTE")),
        ("sector", ("TOT_SEC", "PUB", "PRV", "PRV_DEP", "PRV_IND")),
    ):
        for code in codes:
            assert code in hints["tertiary_enrolment"]["columns_hint"][column]
    wstatus_hint = hints["early_leavers"]["columns_hint"]["wstatus"]
    for code in ("POP", "EMP", "NEMP", "WANT", "NWANT"):
        assert code in wstatus_hint
    assert "Y18-24" in hints["early_leavers"]["columns_hint"]["age"]


def test_educ_warnings_cover_key_order_codes_and_sample() -> None:
    tables = _tables()
    for table_id, table in tables.items():
        for item in [*table["ask_for"], *table["warnings"]]:
            assert isinstance(item, str)
            assert len(item) > 20
        warnings = "\n".join(table["warnings"])
        assert TABLES[table_id]["key_order"] in warnings
        assert "INVALID_QUERY_NB_FILTERS" in warnings
        assert "INVALID_QUERY_DIMENSION_VALUE" in warnings
        assert "EXTRACTION_TOO_BIG" in warnings
        assert "fixed sample" in warnings
        assert TABLES[table_id]["smoke"] in warnings
    enrolment = "\n".join(tables["tertiary_enrolment"]["warnings"])
    assert "Never sum across hierarchy levels" in enrolment
    assert "worktime=TOTAL, sector=TOT_SEC and sex=T" in enrolment
    assert "TOT_FTE" in enrolment
    assert "educ_uoe_enrt06" in enrolment
    leavers = "\n".join(tables["early_leavers"]["warnings"])
    assert "BOOLEAN" in leavers
    assert "POP = EMP + NEMP" in leavers
    assert "Labour Force Survey" in leavers


def test_educ_namespace_is_distinct_from_other_eurostat_sources() -> None:
    registry = load_registry(REGISTRY_PATH)
    namespaces = {
        source["id"]: source.get("discovery", {}).get("namespace")
        for source in registry["sources"]
    }
    assert namespaces["eurostat.dissemination-api"] == "odd.eurostat.latest"
    assert namespaces["eurostat.lfs.unemployment"] != NAMESPACE
    assert [sid for sid, ns in namespaces.items() if ns == NAMESPACE] == [SOURCE_ID]
