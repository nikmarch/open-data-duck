from __future__ import annotations

import json
import re
from pathlib import Path

import duckdb

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "views"
RUN = "fatalities003_2026_10_t01"
NAMESPACE = f"odd.views.{RUN}"
API = f"https://api.viewsforecasting.org/{RUN}"
CM_URL = f"{API}/cm/sb?is_csv=true&pagesize=10000"
PGM_PAGES = [f"{API}/pgm/sb?is_csv=true&pagesize=100000&page={n}" for n in range(1, 6)]
CM_COLUMNS = {
    "country_id": "BIGINT",
    "month_id": "BIGINT",
    "name": "VARCHAR",
    "gwcode": "BIGINT",
    "isoab": "VARCHAR",
    "year": "BIGINT",
    "month": "BIGINT",
    "main_mean_ln": "DOUBLE",
    "main_mean": "DOUBLE",
    "main_dich": "DOUBLE",
}
PGM_RAW_COLUMNS = ["pg_id", "month_id", "main_mean_ln", "main_mean", "main_dich"]
PGM_COLUMNS = [*PGM_RAW_COLUMNS, "year", "month", "lat", "lon"]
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


def test_views_is_a_cc_by_sa_keyless_api_source_pinned_to_one_run() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert "Uppsala University" in source["authority"]
    assert "PRIO" in source["authority"]
    assert source["license_url"] == "https://creativecommons.org/licenses/by-sa/4.0/"
    assert f"v. {RUN}" in source["attribution"]
    assert "CC BY-SA 4.0" in source["attribution"]
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert "auth" not in source
    assert source["release"]["latest"]["source_release"] == RUN
    assert "runs" in source["release"]["latest"]["resolve_sql"]
    assert source["discovery"]["namespace"] == NAMESPACE
    assert list(_tables()) == ["country_month_sb", "priogrid_month_sb"]
    for legacy_field in ("duckdb", "description", "homepage", "ai", "tags", "topics"):
        assert legacy_field not in source


def test_views_discovery_is_safe_and_reads_the_pinned_run() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]

    assert not set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower())) & BLOCKED_TOKENS
    assert discover_sql.count(";") == 1

    rows = _discovery_rows()
    assert list(rows) == ["country_month_sb", "priogrid_month_sb"]

    _, reader, path, layer, options = rows["country_month_sb"]
    assert (reader, path, layer) == ("read_csv", CM_URL, None)
    assert json.loads(options) == {"header": True, "columns": CM_COLUMNS}

    _, reader, path, layer, options = rows["priogrid_month_sb"]
    assert (reader, layer, options) == ("sql", None, None)
    for page in PGM_PAGES:
        assert f"'{page}'" in path
    assert "page=6" not in path
    # The nested reader SQL must parse and expose the derived columns.
    plan = duckdb.connect().execute(f"EXPLAIN {path}").fetchall()
    assert plan


def test_views_derived_priogrid_columns_follow_the_prio_grid_formulas() -> None:
    path = _discovery_rows()["priogrid_month_sb"][2]
    inline = re.sub(r"FROM read_csv\(.*\)$", "FROM sample", path)
    con = duckdb.connect()
    con.execute(
        "CREATE TABLE sample AS SELECT * FROM (VALUES (150191, 593, 2.0936, 7.1141, 1.0), (1, 1, 0.0, 0.0, 0.0), "
        "(259200, 563, 0.0, 0.0, 0.0)) t(pg_id, month_id, main_mean_ln, main_mean, main_dich)"
    )
    rows = con.execute(f"SELECT pg_id, year, month, lat, lon FROM ({inline}) ORDER BY pg_id").fetchall()
    assert rows == [
        (1, 1980, 1, -89.75, -179.75),
        (150191, 2029, 5, 14.25, 35.25),
        (259200, 2026, 11, 89.75, 179.75),
    ]
    assert [d[0] for d in con.execute(f"SELECT * FROM ({inline})").description] == PGM_COLUMNS


def test_views_validations_and_columns_hint_match_the_facade() -> None:
    tables = _tables()
    assert list(tables["country_month_sb"]["columns_hint"]) == list(CM_COLUMNS)
    assert list(tables["priogrid_month_sb"]["columns_hint"]) == PGM_COLUMNS

    for table in tables.values():
        [validation] = table["validations"]
        assert table["ref"] == f"{NAMESPACE}.{table['id']}"
        assert validation["id"] == table["ref"]
        assert validation["release"] == RUN
        assert validation["source_release"] == RUN
        assert validation["compare"] == "exact"
        assert f"FROM {table['ref']}" in validation["odd_sql"]
        assert "read_csv" not in validation["odd_sql"]
        warnings = "\n".join(table["warnings"]).casefold()
        assert "forecast" in warnings
        assert "by-sa" in warnings

    assert f"'{CM_URL}'" in tables["country_month_sb"]["validations"][0]["direct_sql"]
    pgm_direct = tables["priogrid_month_sb"]["validations"][0]["direct_sql"]
    for page in PGM_PAGES:
        assert f"'{page}'" in pgm_direct
