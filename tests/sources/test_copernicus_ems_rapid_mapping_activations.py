from __future__ import annotations

import datetime
import re
from pathlib import Path

import duckdb

from odd.registry import load_registry

ROW_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "copernicus_ems.rapid-mapping.activations"
NAMESPACE = "odd.copernicus_ems.latest"
TABLE_REF = f"{NAMESPACE}.activations"
API_URL = "https://rapidmapping.emergency.copernicus.eu/backend/dashboard-api/public-activations-info/?limit=500"
BLOCKED_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
    "getvariable", "current_setting", "duckdb_settings", "duckdb_secrets",
}
FACADE_COLUMNS = [
    "code", "countries", "event_time", "name", "centroid", "activation_time", "category",
    "last_update", "closed", "gdacs_id", "n_aois", "n_products",
]
# A Django REST page shaped like the live API answer (count/next/previous plus
# a results array) with two activations for the offline facade-SQL test.
# Timestamps are naive ISO text without a zone suffix, as the live API sends
# them, so read_json_auto infers plain TIMESTAMP.
SAMPLE_PAGE = """{
  "count": 2,
  "next": null,
  "previous": null,
  "results": [
    {
      "code": "EMSR798",
      "countries": ["Myanmar"],
      "eventTime": "2025-03-28T06:20:00",
      "name": "Earthquakes in Myanmar",
      "centroid": "POINT (95.9216 22.0128)",
      "activationTime": "2025-03-28T13:33:00",
      "category": "Earthquake",
      "lastUpdate": "2025-05-12T09:14:21.512345",
      "closed": true,
      "gdacsId": "EQ1474477",
      "n_aois": 7,
      "n_products": 15
    },
    {
      "code": "EMSR942",
      "countries": ["France", "French Polynesia"],
      "eventTime": "2026-12-21T12:00:00",
      "name": "Storm in Tuamotu Archipelago, French Polynesia",
      "centroid": "POINT (-147.89622624787813 -15.09854180394393)",
      "activationTime": "2026-12-22T17:35:00",
      "category": "Storm",
      "lastUpdate": "2026-12-26T07:39:37.721213",
      "closed": false,
      "gdacsId": null,
      "n_aois": 5,
      "n_products": 0
    }
  ]
}
"""


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _discovery_rows() -> list[tuple]:
    discover_sql = _source()["discovery"]["discover_sql"]
    return duckdb.connect().execute(discover_sql.rstrip().rstrip(";")).fetchall()


def test_copernicus_ems_activations_is_a_keyless_attribution_only_json_api() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["categories"][0] == "weather-climate-hazards"
    assert source["geography"] == [{"level": "global"}]
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["authority"].startswith("European Commission, Joint Research Centre")
    assert "Copernicus Emergency Management Service" in source["authority"]
    assert source["license_url"] == "https://mapping.emergency.copernicus.eu/terms-and-conditions/"
    assert "© European Union" in source["attribution"]
    assert "EMSR<nnn>" in source["attribution"]
    assert "Regulation (EU) 2021/696" in source["attribution"]
    assert "citation-guidelines" in source["attribution"]
    assert source["release"]["latest"]["method"] == "static-url"
    assert source["release"]["latest"]["url"] == API_URL
    assert "resolve_sql" not in source["release"]["latest"]
    assert "auth" not in source
    assert source["discovery"]["namespace"] == NAMESPACE
    assert [table["id"] for table in source["tables"]] == ["activations"]
    for legacy_field in ("duckdb", "description", "homepage", "ai", "tags", "topics", "coverage", "cadence"):
        assert legacy_field not in source


def test_copernicus_ems_activations_validation_pair_reads_the_same_page_as_the_facade() -> None:
    source = _source()
    [table] = source["tables"]
    [validation] = table["validations"]
    discover_sql = source["discovery"]["discover_sql"]

    assert table["ref"] == TABLE_REF
    assert table["rows_estimate"] > 0
    assert ROW_DATE.fullmatch(table["rows_as_of"])
    assert table["rows_basis"] == "full"
    assert validation["id"] == table["ref"]
    assert validation["release"] == "latest"
    assert validation["source_release_floats"] is True
    assert validation["compare"] == "exact"
    assert validation["order_by"] == ["code"]
    assert validation["limit"] == 10

    assert validation["direct_sql"].startswith("INSTALL httpfs; LOAD httpfs;\n")
    assert "unnest(results, recursive := true)" in validation["direct_sql"]
    assert f"'{API_URL}'" in validation["direct_sql"]
    assert f"''{API_URL}''" in discover_sql
    assert "offset=" not in validation["direct_sql"]
    assert "offset=" not in discover_sql

    assert validation["odd_sql"].startswith("LOAD open_data_duck;\nATTACH ':memory:' AS odd (TYPE open_data_duck);\n")
    assert f"FROM {TABLE_REF}" in validation["odd_sql"]
    assert "read_json" not in validation["odd_sql"]
    assert "httpfs" not in validation["odd_sql"]
    for sql in (validation["direct_sql"], validation["odd_sql"]):
        assert "category = 'Earthquake'" in sql
        assert "ORDER BY code" in sql
        assert "LIMIT 10;" in sql
    # The direct side reads the raw camelCase API fields and aliases them to
    # the snake_case facade names so the two result sets compare exactly.
    assert "CAST(activationTime AS DATE) AS activation_date" in validation["direct_sql"]
    assert "gdacsId AS gdacs_id" in validation["direct_sql"]
    assert "CAST(activation_time AS DATE) AS activation_date" in validation["odd_sql"]
    assert "activationTime" not in validation["odd_sql"]
    assert "gdacsId" not in validation["odd_sql"]


def test_copernicus_ems_activations_discovery_row_is_a_single_safe_sql_facade() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]

    tokens = set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower()))
    assert not tokens & BLOCKED_TOKENS
    # Native ValidateSourceControlledSql rejects any literal ';' (even inside
    # string literals), so the whole discover_sql must be one statement.
    assert discover_sql.count(";") == 1
    assert discover_sql.rstrip().endswith(";")

    [(name, reader, path)] = _discovery_rows()
    assert (name, reader) == ("activations", "sql")
    assert ";" not in path
    assert path.lstrip().upper().startswith("SELECT ")
    assert "unnest(results) AS r" in path
    assert f"'{API_URL}'" in path
    assert "r.eventTime AS event_time" in path
    assert "r.activationTime AS activation_time" in path
    assert "r.gdacsId AS gdacs_id" in path
    # The nested path SQL is itself source-controlled: it must parse as a
    # single SELECT with the exact flattened column list, in order.
    projected = re.findall(r"\sAS\s+([a-z][a-z0-9_]*)\b", path.split("FROM (")[0])
    assert projected == FACADE_COLUMNS


def test_copernicus_ems_activations_facade_sql_flattens_a_results_page(tmp_path: Path) -> None:
    """The discovery SELECT, pointed at a local JSON page shaped like the API, yields the documented columns."""
    sample = tmp_path / "cems_page.json"
    sample.write_text(SAMPLE_PAGE, encoding="utf-8")
    [(_, _, path)] = _discovery_rows()
    local_sql = path.replace(f"'{API_URL}'", f"'{sample.as_posix()}'")

    con = duckdb.connect()
    described = con.execute(f"DESCRIBE {local_sql}").fetchall()
    columns = [row[0] for row in described]
    assert columns == FACADE_COLUMNS
    types = {row[0]: row[1] for row in described}
    assert types["countries"] == "VARCHAR[]"
    assert types["event_time"] == "TIMESTAMP"
    assert types["activation_time"] == "TIMESTAMP"
    assert types["closed"] == "BOOLEAN"
    assert types["n_aois"] == "BIGINT"
    assert types["n_products"] == "BIGINT"

    rows = con.execute(
        f"SELECT code, countries, CAST(activation_time AS DATE)::VARCHAR, CAST(event_time AS DATE)::VARCHAR, "
        f"name, category, centroid, closed, gdacs_id, n_aois, n_products, CAST(last_update AS TIMESTAMP)::VARCHAR "
        f"FROM ({local_sql}) ORDER BY code"
    ).fetchall()
    assert rows == [
        (
            "EMSR798", ["Myanmar"], "2025-03-28", "2025-03-28", "Earthquakes in Myanmar", "Earthquake",
            "POINT (95.9216 22.0128)", True, "EQ1474477", 7, 15, "2025-05-12 09:14:21.512345",
        ),
        (
            "EMSR942", ["France", "French Polynesia"], "2026-12-22", "2026-12-21",
            "Storm in Tuamotu Archipelago, French Polynesia", "Storm",
            "POINT (-147.89622624787813 -15.09854180394393)", False, None, 5, 0, "2026-12-26 07:39:37.721213",
        ),
    ]
    # The validation pair's facade projection runs against the same SELECT.
    [validation] = _source()["tables"][0]["validations"]
    facade_select = validation["odd_sql"].split("FROM odd.")[0].split("\n", 2)[2]
    earthquakes = con.execute(
        f"{facade_select} FROM ({local_sql}) WHERE category = 'Earthquake' ORDER BY code LIMIT 10"
    ).fetchall()
    assert earthquakes == [("EMSR798", ["Myanmar"], datetime.date(2025, 3, 28), "Earthquakes in Myanmar", "EQ1474477")]


def test_copernicus_ems_activations_columns_hint_matches_the_facade_and_warns_about_scope() -> None:
    [table] = _source()["tables"]

    assert list(table["columns_hint"]) == FACADE_COLUMNS
    assert "EMSR" in table["columns_hint"]["code"]
    assert "unnest(countries)" in table["columns_hint"]["countries"]
    assert "ST_GeomFromText" in table["columns_hint"]["centroid"]
    assert "gdacs.events" in table["columns_hint"]["gdacs_id"]
    assert "NULL" in table["columns_hint"]["gdacs_id"]
    assert "in progress" in table["columns_hint"]["n_products"]
    warnings = "\n".join(table["warnings"]).casefold()
    assert "2023 onward" in warnings
    assert "backend" in warnings and "could change" in warnings
    assert "limit=500" in warnings and "offset" in warnings
    assert "gdacs_id is null" in warnings
    assert "restricted activations" in warnings
    assert "n_products = 0" in warnings
    assert "st_geomfromtext" in warnings
    assert "attribution is required" in warnings
    assert "smoke sample" in warnings and "273 distinct codes" in warnings
    ask_for = "\n".join(table["ask_for"]).casefold()
    assert "hazard category" in ask_for
    assert "country" in ask_for
    assert "2023-03-24" in ask_for


def test_copernicus_ems_activations_list_items_are_strings() -> None:
    [table] = _source()["tables"]
    for key in ("ask_for", "warnings"):
        items = table[key]
        assert isinstance(items, list) and items
        assert all(isinstance(item, str) and item.strip() for item in items), key
