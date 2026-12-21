from __future__ import annotations

import json
import re
from pathlib import Path

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "bjs.ncvs"
NAMESPACE = "odd.bjs_ncvs.latest"
BASE_URL = "https://api.ojp.gov/bjsdataset/v1"
PERSONAL_COLUMNS = [
    "idper", "yearq", "year", "ager", "sex", "hispanic", "race", "race_ethnicity",
    "hincome1", "hincome2", "marital", "popsize", "region", "msa", "locality",
    "educatn1", "educatn2", "veteran", "citizen", "newcrime", "newoff", "seriousviolent",
    "notify", "vicservices", "locationr", "direl", "weapon", "weapcat", "injury",
    "serious", "treatment", "offenderage", "offendersex", "offtracenew", "wgtviccy",
    "series", "newwgt", "pseudostratum", "secucode",
]
HOUSEHOLD_COLUMNS = [
    "idhh", "yearq", "year", "hhage", "hhsex", "hhhisp", "hhrace", "hhrace_ethnicity",
    "hincome1", "hincome2", "hnumber", "popsize", "region", "msa", "locality",
    "newcrime", "newoff", "notify", "vicservices", "locationr", "wgtviccy", "series",
    "newwgt", "pseudostratum", "secucode",
]
TABLES = {
    "personal_victimization": ("gcuy-rt5g", PERSONAL_COLUMNS, "idper"),
    "household_victimization": ("gkck-euys", HOUSEHOLD_COLUMNS, "idhh"),
}
# api.ojp.gov's firewall answers any $where with an HTML "Network Error" page;
# the SoQL simple column filter returns the same rows.
YEAR_FILTERS = {
    "personal_victimization": "$where=year=%272024%27",
    "household_victimization": "year=2024",
}
BLOCKED_SQL_TOKENS = {
    "alter", "attach", "call", "checkpoint", "copy", "create", "delete", "detach", "drop",
    "export", "import", "insert", "install", "load", "pragma", "reset", "set", "update", "vacuum",
}


def _sample_url(table_id: str) -> str:
    dataset, columns, key = TABLES[table_id]
    return (
        f"{BASE_URL}/{dataset}.csv"
        f"?$select={','.join(columns)}"
        f"&{YEAR_FILTERS[table_id]}"
        f"&$order={key},yearq,newoff,newwgt&$limit=50000"
    )


def _load_source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _tables() -> dict[str, dict]:
    return {table["id"]: table for table in _load_source()["tables"]}


def test_bjs_ncvs_declares_bounded_soda_facade() -> None:
    source = _load_source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "socrata"
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["license_url"] == "https://www.usa.gov/government-works"
    assert "public domain" in source["attribution"].casefold()
    assert "gcuy-rt5g" in source["attribution"]
    assert "gkck-euys" in source["attribution"]
    assert source["release"]["latest"]["method"] == "static-soda-export"
    assert source["release"]["latest"]["url"] == f"{BASE_URL}/gcuy-rt5g.csv"
    assert source["discovery"]["namespace"] == NAMESPACE
    assert list(_tables()) == list(TABLES)
    for table_id, table in _tables().items():
        assert table["ref"] == f"{NAMESPACE}.{table_id}"


def test_bjs_ncvs_validation_pairs_match() -> None:
    def _select_list(sql: str) -> str:
        return sql[sql.index("SELECT") : sql.index("FROM")]

    for table_id, table in _tables().items():
        validation = table["validations"][0]
        assert validation["id"] == table["ref"]
        assert validation["release"] == "latest"
        assert validation["compare"] == "exact"
        assert validation["order_by"] == ["row_count"]
        assert validation["limit"] == 1
        assert f"'{_sample_url(table_id)}'" in validation["direct_sql"]
        assert "header = true" in validation["direct_sql"]
        assert "all_varchar = true" in validation["direct_sql"]
        assert f"FROM {table['ref']};" in validation["odd_sql"]
        assert "httpfs" not in validation["odd_sql"]
        assert _select_list(validation["direct_sql"]) == _select_list(validation["odd_sql"])
        assert "sum(CAST(newwgt AS DOUBLE))" in validation["direct_sql"]


def test_bjs_ncvs_discovery_row_shape() -> None:
    discover_sql = _load_source()["discovery"]["discover_sql"]

    for table_id in TABLES:
        assert f"'{table_id}' AS name" in discover_sql
        assert f"'{_sample_url(table_id)}' AS path" in discover_sql
    assert discover_sql.count("'read_csv_auto' AS reader") == 2
    assert discover_sql.count("NULL AS layer") == 2
    assert discover_sql.count("UNION ALL") == 1
    options = re.findall(r"'(\{.*?\})' AS reader_options", discover_sql)
    assert [json.loads(item) for item in options] == [{"header": True, "all_varchar": True}] * 2
    assert discover_sql.count(";") == 1


def test_bjs_ncvs_discover_sql_avoids_blocked_tokens() -> None:
    """The native source-SQL validator tokenizes on non-alphanumerics without
    respecting string literals, so the URLs must not contain blocked keywords."""
    discover_sql = _load_source()["discovery"]["discover_sql"]
    tokens = set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower()))
    assert not tokens & BLOCKED_SQL_TOKENS


def test_bjs_ncvs_columns_hint_cover_selected_columns() -> None:
    for table_id, (_, columns, _) in TABLES.items():
        columns_hint = _tables()[table_id]["columns_hint"]
        assert list(columns_hint) == columns
        assert all(isinstance(value, str) and value for value in columns_hint.values())
        assert "DOUBLE" in columns_hint["newwgt"]


def test_bjs_ncvs_warnings_cover_weights_codes_and_sample() -> None:
    for table in _tables().values():
        for item in [*table["ask_for"], *table["warnings"]]:
            assert isinstance(item, str)
            assert len(item) > 20
        warnings = "\n".join(table["warnings"]).casefold()
        assert "not victimization estimates" in warnings
        assert "pseudostratum" in warnings
        assert "split sample" in warnings
        assert "year='2024'" in warnings
        assert "$limit" in warnings
        assert any("weighted" in item for item in table["ask_for"])
    assert "row_count=1073" in "\n".join(_tables()["personal_victimization"]["warnings"])
    assert "row_count=3326" in "\n".join(_tables()["household_victimization"]["warnings"])
    assert "$where" not in _sample_url("household_victimization")
    assert "network error" in "\n".join(_tables()["household_victimization"]["warnings"]).casefold()


def test_bjs_ncvs_owns_namespace_without_collision() -> None:
    registry = load_registry(REGISTRY_PATH)
    refs = [
        table["ref"]
        for source in registry["sources"]
        if source.get("discovery", {}).get("namespace") == NAMESPACE
        for table in source.get("tables", [])
    ]
    assert refs == [f"{NAMESPACE}.{table_id}" for table_id in TABLES]
