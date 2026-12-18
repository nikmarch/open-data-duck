from __future__ import annotations

import json
import re
from pathlib import Path

import duckdb

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "jma.bosai.earthquake-list"
NAMESPACE = "odd.jma.latest"
JSON_URL = "https://www.jma.go.jp/bosai/quake/data/list.json"
BLOCKED_SOURCE_SQL_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
}

# Trimmed copies of real list.json entries (2026-12-16): one hypocentre+intensity bulletin,
# one intensity-only flash report (empty mag/cod), one hypocentre-only bulletin (empty maxi,
# numeric ser), and the same event re-issued with a 5+ intensity.
FIXTURE = [
    {
        "ctt": "20261216133650", "eid": "20261216133408", "rdt": "2026-12-16T13:36:00+09:00",
        "ttl": "震源・震度情報", "ift": "発表", "ser": "1", "at": "2026-12-16T13:34:00+09:00",
        "anm": "熊本県熊本地方", "acd": "741", "cod": "+32.5+130.6-10000/", "mag": "3.6", "maxi": "2",
        "int": [{"code": "43", "maxi": "2", "city": [{"code": "4320200", "maxi": "2"}]}],
        "json": "20261216133650_20261216133408_VXSE5k_1.json",
        "en_ttl": "Earthquake and Seismic Intensity Information", "en_anm": "Kumamoto Prefecture Kumamoto",
    },
    {
        "ctt": "20261213165530", "eid": "20261214015359", "rdt": "2026-12-14T01:55:00+09:00",
        "ttl": "震度速報", "ift": "発表", "ser": 0, "at": "2026-12-14T01:54:00+09:00",
        "anm": "", "acd": "", "cod": "", "mag": "", "maxi": "3",
        "int": [{"code": "03", "maxi": "3", "city": []}],
        "json": "20261213165530_20261214015359_VXSE51_1.json",
        "en_ttl": "Seismic Intensity Information", "en_anm": "",
    },
    {
        "ctt": "20261213165700", "eid": "20261214015359", "rdt": "2026-12-14T01:57:00+09:00",
        "ttl": "震源に関する情報", "ift": "発表", "ser": 0, "at": "2026-12-14T01:53:00+09:00",
        "anm": "岩手県沖", "acd": "211", "cod": "+39.3+142.1-50000/", "mag": "4.4", "maxi": "",
        "int": [],
        "json": "20261213165700_20261214015359_VXSE52_1.json",
        "en_ttl": "Earthquake Information", "en_anm": "Off the Coast of Iwate Prefecture",
    },
    {
        "ctt": "20261210120000", "eid": "20261210205900", "rdt": "2026-12-10T21:00:00+09:00",
        "ttl": "震源・震度情報", "ift": "発表", "ser": "2", "at": "2026-12-10T20:59:00+09:00",
        "anm": "石川県能登地方", "acd": "390", "cod": "+37.5+137.2-10000/", "mag": "5.9", "maxi": "5+",
        "int": [{"code": "17", "maxi": "5+", "city": [{"code": "1720400", "maxi": "5+"}]}],
        "json": "20261210120000_20261210205900_VXSE53_2.json",
        "en_ttl": "Earthquake and Seismic Intensity Information", "en_anm": "Noto, Ishikawa Prefecture",
    },
]


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _fixture_connection(tmp_path: Path) -> tuple[duckdb.DuckDBPyConnection, str]:
    path = tmp_path / "list.json"
    path.write_text(json.dumps(FIXTURE, ensure_ascii=False), encoding="utf-8")
    con = duckdb.connect()
    con.execute("SET TimeZone = 'UTC'")
    return con, str(path)


def test_jma_earthquake_list_is_an_attribution_latest_json_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["license_url"] == "https://www.jma.go.jp/jma/en/copyright.html"
    assert "Japan Meteorological Agency" in source["authority"]
    assert "Public Data License 1.0" in source["attribution"]
    assert JSON_URL in source["attribution"]
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["release"]["latest"]["url"] == JSON_URL
    assert source["discovery"]["namespace"] == NAMESPACE
    assert [table["id"] for table in source["tables"]] == ["earthquake_list"]


def test_jma_earthquake_list_validation_pair_matches() -> None:
    table = _source()["tables"][0]
    validation = table["validations"][0]

    assert table["ref"] == f"{NAMESPACE}.earthquake_list"
    assert validation["id"] == table["ref"]
    assert validation["release"] == "latest"
    assert validation["compare"] == "exact"
    assert validation["limit"] == 5
    assert f"read_json_auto('{JSON_URL}')" in validation["direct_sql"]
    assert f"FROM {table['ref']}" in validation["odd_sql"]
    assert "read_json" not in validation["odd_sql"]
    for sql_field in ("direct_sql", "odd_sql"):
        sql = validation[sql_field]
        assert 'SELECT eid, CAST("at" AS VARCHAR) AS origin_time, anm, en_anm, mag, maxi' in sql
        assert "WHERE TRY_CAST(mag AS DOUBLE) >= 4.0" in sql
        assert 'ORDER BY "at" DESC, eid' in sql
        assert "LIMIT 5" in sql


def test_jma_earthquake_list_discovery_row_is_safe() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]

    tokens = set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower()))
    assert not tokens & BLOCKED_SOURCE_SQL_TOKENS
    assert discover_sql.count(";") == 1

    rows = duckdb.connect().execute(discover_sql.rstrip().rstrip(";")).fetchall()
    assert rows == [("earthquake_list", "read_json_auto", JSON_URL)]


def test_jma_earthquake_list_fixture_reads_with_expected_types(tmp_path: Path) -> None:
    con, path = _fixture_connection(tmp_path)
    types = dict(
        (name, column_type)
        for name, column_type, *_ in con.execute(f"DESCRIBE SELECT * FROM read_json_auto('{path}')").fetchall()
    )

    assert set(types) == set(_source()["tables"][0]["columns_hint"])
    assert types["at"] == "TIMESTAMP WITH TIME ZONE"
    assert types["rdt"] == "TIMESTAMP WITH TIME ZONE"
    assert types["mag"] == "VARCHAR"
    assert types["maxi"] == "VARCHAR"
    assert types["eid"] == "VARCHAR"
    assert types["int"].startswith("STRUCT(")


def test_jma_earthquake_list_validation_query_on_fixture(tmp_path: Path) -> None:
    con, path = _fixture_connection(tmp_path)
    direct_sql = _source()["tables"][0]["validations"][0]["direct_sql"]
    query = direct_sql.split("\n", 1)[1].replace(JSON_URL, path).rstrip().rstrip(";")

    # Empty mag on the flash report drops out through TRY_CAST; at is normalised to UTC.
    assert con.execute(query).fetchall() == [
        ("20261214015359", "2026-12-13 16:53:00+00", "岩手県沖", "Off the Coast of Iwate Prefecture", "4.4", ""),
        ("20261210205900", "2026-12-10 11:59:00+00", "石川県能登地方", "Noto, Ishikawa Prefecture", "5.9", "5+"),
    ]


def test_jma_earthquake_list_cod_and_dedup_recipes(tmp_path: Path) -> None:
    con, path = _fixture_connection(tmp_path)

    assert con.execute(f"SELECT count(*), count(DISTINCT eid) FROM read_json_auto('{path}')").fetchone() == (4, 3)
    parsed = con.execute(
        f"""
        SELECT CAST(m[1] AS DOUBLE), CAST(m[2] AS DOUBLE), -CAST(m[3] AS DOUBLE) / 1000
        FROM (
            SELECT regexp_extract(cod, '^([+-][0-9.]+)([+-][0-9.]+)([+-][0-9]+)/$', ['lat', 'lon', 'depth']) AS s
            FROM read_json_auto('{path}')
            WHERE eid = '20261214015359' AND cod <> ''
        ), LATERAL (SELECT [s.lat, s.lon, s.depth] AS m)
        """
    ).fetchall()
    assert parsed == [(39.3, 142.1, 50.0)]


def test_jma_earthquake_list_warnings_cover_known_traps() -> None:
    warnings = "\n".join(_source()["tables"][0]["warnings"]).casefold()

    assert "rolling" in warnings and "not a historical" in warnings
    assert "deduplicate by eid" in warnings
    assert "try_cast" in warnings and "5+" in warnings
    assert "metres" in warnings
    assert "timezone" in warnings
