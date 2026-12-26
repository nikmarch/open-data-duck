from __future__ import annotations

import json
import re
from pathlib import Path

import duckdb

from odd.registry import load_registry

ROW_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")

REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "noaa.ncei.hazel"
NAMESPACE = "odd.noaa_ncei_hazel.x2020_2025"
API_BASE = "https://www.ngdc.noaa.gov/hazel/hazard-service/api/v1"
WINDOW = "minYear=2020&maxYear=2025"
PAGE_URLS = {
    "earthquakes": (
        f"{API_BASE}/earthquakes?{WINDOW}&page=1",
        f"{API_BASE}/earthquakes?{WINDOW}&page=2",
    ),
    "tsunami_events": (f"{API_BASE}/tsunamis/events?{WINDOW}&page=1",),
    "volcano_events": (f"{API_BASE}/volcanoes?{WINDOW}&page=1",),
}
TABLE_REFS = {table_id: f"{NAMESPACE}.{table_id}" for table_id in PAGE_URLS}
BLOCKED_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
    "getvariable", "current_setting", "duckdb_settings", "duckdb_secrets",
}
IMPACT_COLUMNS = (
    "deaths", "deathsAmountOrder", "injuries", "injuriesAmountOrder", "missing", "missingAmountOrder",
    "damageMillionsDollars", "damageAmountOrder", "housesDestroyed", "housesDestroyedAmountOrder",
    "deathsTotal", "deathsAmountOrderTotal", "injuriesTotal", "injuriesAmountOrderTotal",
    "missingTotal", "missingAmountOrderTotal", "damageMillionsDollarsTotal", "damageAmountOrderTotal",
    "housesDestroyedTotal", "housesDestroyedAmountOrderTotal",
)
# One API page shaped like the live HazEL answer: `items` plus paging metadata.
# The first item omits optional keys (no deaths, no missing) and the second
# carries an unknown extra key, so the test proves the explicit column schema
# keeps the facade shape stable.
SAMPLE_EARTHQUAKE_PAGE = {
    "items": [
        {
            "id": 10662, "year": 2023, "month": 2, "day": 6, "hour": 1, "minute": 17, "second": 34.0,
            "locationName": "TURKEY: KAHRAMANMARAS; SYRIA", "latitude": 37.226, "longitude": 37.014,
            "eqDepth": 10, "eqMagnitude": 7.8, "intensity": 11, "deaths": 56697, "deathsAmountOrder": 4,
            "injuriesAmountOrder": 4, "damageMillionsDollars": 34000.0, "damageAmountOrder": 4,
            "housesDestroyed": 160000, "housesDestroyedAmountOrder": 4, "tsunamiEventId": 5836,
            "eqMagMw": 7.8, "publish": True, "deathsTotal": 56697, "deathsAmountOrderTotal": 4,
            "injuriesAmountOrderTotal": 4, "damageMillionsDollarsTotal": 34000.0, "damageAmountOrderTotal": 4,
            "housesDestroyedTotal": 160000, "housesDestroyedAmountOrderTotal": 4, "country": "TURKEY",
            "regionCode": 140, "injuries": 107204, "injuriesTotal": 107204,
        },
        {
            "id": 10999, "year": 2024, "month": 1, "day": 1, "locationName": "JAPAN: NOTO PENINSULA",
            "latitude": 37.49, "longitude": 137.27, "eqDepth": 10, "eqMagnitude": 7.5, "deaths": 245,
            "deathsAmountOrder": 3, "country": "JAPAN", "publish": True, "deathsTotal": 245,
            "deathsAmountOrderTotal": 3, "regionCode": 30, "someFutureKey": "ignored",
        },
    ],
    "page": 1,
    "totalPages": 1,
    "itemsPerPage": 200,
    "totalItems": 2,
}


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _tables() -> dict[str, dict]:
    return {table["id"]: table for table in _source()["tables"]}


def _discovery_rows() -> dict[str, tuple[str, str]]:
    discover_sql = _source()["discovery"]["discover_sql"]
    rows = duckdb.connect().execute(discover_sql.rstrip().rstrip(";")).fetchall()
    return {name: (reader, path) for name, reader, path in rows}


def test_hazel_is_a_keyless_public_domain_json_api_window() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["categories"][0] == "weather-climate-hazards"
    assert source["geography"] == [{"level": "global"}]
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["authority"].startswith("NOAA National Centers for Environmental Information")
    assert "World Data Service" in source["authority"]
    assert source["license_url"] == "https://www.noaa.gov/information-technology/open-data-dissemination"
    assert "public domain" in source["attribution"]
    for doi in ("10.7289/V5TD9V7K", "10.7289/V5PN93H7", "10.7289/V5JW8BSH"):
        assert doi in source["attribution"]
    assert source["release"]["latest"]["method"] == "static-hazel-api-window"
    assert source["release"]["latest"]["url"] == PAGE_URLS["earthquakes"][0]
    assert source["release"]["latest"]["source_release"] == "2020-2025"
    assert "resolve_sql" not in source["release"]["latest"]
    assert "auth" not in source
    assert source["discovery"]["namespace"] == NAMESPACE
    assert [table["id"] for table in source["tables"]] == list(PAGE_URLS)
    for legacy_field in ("duckdb", "description", "homepage", "ai", "tags", "topics", "coverage", "cadence"):
        assert legacy_field not in source


def test_hazel_tables_each_carry_one_exact_validation_against_their_own_pages() -> None:
    tables = _tables()
    discover_sql = _source()["discovery"]["discover_sql"]

    for table_id, table_ref in TABLE_REFS.items():
        table = tables[table_id]
        assert table["ref"] == table_ref
        assert table["rows_estimate"] > 0
        assert ROW_DATE.fullmatch(table["rows_as_of"])
        assert table["rows_basis"] == "sample"
        [validation] = table["validations"]
        assert validation["id"] == table_ref
        assert validation["release"] == "x2020_2025"
        assert validation["source_release"] == "2020-2025"
        assert validation["compare"] == "exact"
        assert validation["order_by"] == ["id"]
        assert validation["limit"] == 10

        assert validation["direct_sql"].startswith("INSTALL httpfs; LOAD httpfs;\n")
        assert "unnest(items, recursive := true)" in validation["direct_sql"]
        assert "columns = {items: 'STRUCT(" in validation["direct_sql"]
        for url in PAGE_URLS[table_id]:
            assert f"'{url}'" in validation["direct_sql"]
            assert f"''{url}''" in discover_sql
        assert "ORDER BY id" in validation["direct_sql"]

        assert validation["odd_sql"].startswith(
            "LOAD open_data_duck;\nATTACH ':memory:' AS odd (TYPE open_data_duck);\n"
        )
        assert f"FROM {table_ref}" in validation["odd_sql"]
        assert "read_json" not in validation["odd_sql"]
        assert "httpfs" not in validation["odd_sql"]
        assert "ORDER BY id" in validation["odd_sql"]
        assert "LIMIT 10;" in validation["odd_sql"]

    # Only the 2020-2025 window pages are referenced; no third earthquake page
    # and no other year window leaked into the SQL.
    assert "page=3" not in discover_sql
    assert "minYear=2020&maxYear=2025" in discover_sql
    assert discover_sql.count("minYear=") == 4
    assert discover_sql.count("minYear=2020&maxYear=2025") == 4


def test_hazel_discovery_sql_is_single_statement_and_blocklist_safe() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]

    tokens = set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower()))
    assert not tokens & BLOCKED_TOKENS
    # Native ValidateSourceControlledSql rejects any literal ';' (even inside
    # string literals), so the whole discover_sql must be one statement and the
    # nested facade SQL may carry none.
    assert discover_sql.count(";") == 1
    assert discover_sql.rstrip().endswith(";")

    rows = _discovery_rows()
    assert list(rows) == list(PAGE_URLS)
    for table_id, (reader, path) in rows.items():
        assert reader == "sql"
        assert ";" not in path
        assert path.lstrip().upper().startswith("SELECT ")
        assert "unnest(items, recursive := true)" in path
        assert "read_json(" in path
        assert "read_json_auto" not in path
        for url in PAGE_URLS[table_id]:
            assert f"'{url}'" in path
        nested_tokens = set(re.findall(r"[A-Za-z0-9_]+", path.lower()))
        assert not nested_tokens & BLOCKED_TOKENS


def _facade_columns(path: str) -> list[str]:
    [schema] = re.findall(r"STRUCT\((.*?)\)\[\]", path, flags=re.DOTALL)
    return [part.strip().split()[0] for part in schema.split(",")]


def test_hazel_columns_hint_keys_are_real_facade_columns() -> None:
    tables = _tables()
    rows = _discovery_rows()

    for table_id, (_, path) in rows.items():
        columns = _facade_columns(path)
        assert len(columns) == len(set(columns)), table_id
        assert columns[:2] == ["id", "year"]
        hint_keys = set(tables[table_id]["columns_hint"])
        assert hint_keys <= set(columns), (table_id, hint_keys - set(columns))
        for impact in IMPACT_COLUMNS:
            assert impact in columns, (table_id, impact)
    assert len(_facade_columns(rows["earthquakes"][1])) == 48
    assert len(_facade_columns(rows["tsunami_events"][1])) == 49
    assert len(_facade_columns(rows["volcano_events"][1])) == 43
    assert "housesDamaged" in _facade_columns(rows["earthquakes"][1])
    assert "housesDamaged" in _facade_columns(rows["tsunami_events"][1])
    assert "housesDamaged" not in _facade_columns(rows["volcano_events"][1])
    assert "vei" in _facade_columns(rows["volcano_events"][1])
    assert {"eventValidity", "causeCode", "maxWaterHeight", "numRunups"} <= set(
        _facade_columns(rows["tsunami_events"][1])
    )


def test_hazel_earthquake_facade_sql_keeps_columns_stable_on_a_local_page(tmp_path: Path) -> None:
    """The discovery SELECT, pointed at a local page, yields the declared 48 columns with typed NULLs."""
    sample = tmp_path / "earthquakes_page.json"
    sample.write_text(json.dumps(SAMPLE_EARTHQUAKE_PAGE), encoding="utf-8")
    _, path = _discovery_rows()["earthquakes"]
    local_sql = path
    for url in PAGE_URLS["earthquakes"]:
        local_sql = local_sql.replace(f"'{url}'", f"'{sample.as_posix()}'")

    con = duckdb.connect()
    described = con.execute(f"DESCRIBE {local_sql}").fetchall()
    columns = [row[0] for row in described]
    assert columns == _facade_columns(path)
    types = {row[0]: row[1] for row in described}
    assert types["id"] == "BIGINT"
    assert types["second"] == "DOUBLE"
    assert types["eqMagnitude"] == "DOUBLE"
    assert types["deaths"] == "BIGINT"
    assert types["missing"] == "BIGINT"
    assert types["publish"] == "BOOLEAN"
    assert types["country"] == "VARCHAR"
    assert "someFutureKey" not in columns

    rows = con.execute(
        f"SELECT id, year, month, day, country, locationName, eqMagnitude, deaths, deathsAmountOrder, "
        f"missing, missingAmountOrder, tsunamiEventId, volcanoEventId, eqMagMl, housesDamaged, publish "
        f"FROM ({local_sql}) WHERE year = 2023 AND deaths >= 100 ORDER BY id LIMIT 10"
    ).fetchall()
    # The same file is listed twice (both page URLs point at it), so the
    # matching event appears twice; the real pages are disjoint.
    assert rows == [
        (10662, 2023, 2, 6, "TURKEY", "TURKEY: KAHRAMANMARAS; SYRIA", 7.8, 56697, 4, None, None, 5836, None, None, None, True),
    ] * 2
    [(count, distinct_ids, null_missing, null_hour)] = con.execute(
        f"SELECT count(*), count(DISTINCT id), count(*) FILTER (WHERE missing IS NULL), "
        f"count(*) FILTER (WHERE hour IS NULL) FROM ({local_sql})"
    ).fetchall()
    assert (count, distinct_ids, null_missing, null_hour) == (4, 2, 4, 2)


def test_hazel_hints_warn_about_window_null_impacts_and_head_403() -> None:
    tables = _tables()

    for table_id, table in tables.items():
        warnings = "\n".join(table["warnings"]).casefold()
        assert "fixed bounded window" in warnings and "minyear=2020" in warnings, table_id
        assert "null when nothing was reported" in warnings, table_id
        assert "*total" in warnings, table_id
        assert "head with http 403" in warnings, table_id
        assert "smoke sample" in warnings and "2026-12-26" in warnings, table_id
        assert "re-read" in warnings, table_id
        ask_for = "\n".join(table["ask_for"]).casefold()
        assert "year range" in ask_for and "2020-2025" in ask_for, table_id
        assert "limit" in ask_for, table_id

    assert "0 none, 1 few" in tables["earthquakes"]["columns_hint"]["deathsAmountOrder"]
    assert "not an iso code" in tables["earthquakes"]["columns_hint"]["country"].casefold()
    assert "tsunami_events.id" in tables["earthquakes"]["columns_hint"]["tsunamiEventId"]
    assert "6,600" in "\n".join(tables["earthquakes"]["warnings"])
    assert "4 definite tsunami" in tables["tsunami_events"]["columns_hint"]["eventValidity"]
    assert "8 landslide" in tables["tsunami_events"]["columns_hint"]["causeCode"]
    assert "eventvalidity >= 3" in "\n".join(tables["tsunami_events"]["warnings"]).casefold()
    assert "tsunamis/runups" in "\n".join(tables["tsunami_events"]["warnings"])
    assert "mixed case" in tables["volcano_events"]["columns_hint"]["country"]
    assert "upper()" in "\n".join(tables["volcano_events"]["warnings"])
    assert "null for 12 of 30" in "\n".join(tables["volcano_events"]["warnings"]).casefold()
    assert "Volcanic Explosivity Index" in tables["volcano_events"]["columns_hint"]["vei"]


def test_hazel_list_items_are_strings() -> None:
    for table in _source()["tables"]:
        for key in ("ask_for", "warnings"):
            items = table[key]
            assert isinstance(items, list) and items
            assert all(isinstance(item, str) and item.strip() for item in items), (table["id"], key)
