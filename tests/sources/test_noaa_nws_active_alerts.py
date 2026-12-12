from __future__ import annotations

from pathlib import Path

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SAMPLE_URL = "https://api.weather.gov/alerts/active?status=actual&message_type=alert&area=AK"
VALIDATION_COLUMNS = ["alert_id", "event", "severity", "area_desc", "sent"]
FACADE_COLUMNS = [
    "alert_id",
    "event",
    "severity",
    "certainty",
    "urgency",
    "area_desc",
    "sender_name",
    "sent",
    "effective",
    "expires",
    "ends",
    "headline",
    "description",
    "ugc_codes",
    "affected_zones",
]


def _load_source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == "noaa.nws.active-alerts")


def test_nws_active_alerts_declares_bounded_flattened_geojson_facade() -> None:
    source = _load_source()
    table = source["tables"][0]
    validation = table["validations"][0]
    metadata = "\n".join(
        [
            source["name"],
            source["authority"],
            source["attribution"],
            table["description"],
            "\n".join(table.get("ask_for", [])),
            "\n".join(table.get("warnings", [])),
            "\n".join(table.get("columns_hint", {}).values()),
            validation["direct_sql"],
            validation["odd_sql"],
            source["discovery"]["discover_sql"],
        ]
    ).casefold()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["license_url"] == "https://www.weather.gov/disclaimer"
    assert source["release"]["latest"] == {
        "method": "static-nws-api-active-alerts-sample",
        "url": SAMPLE_URL,
    }
    assert source["discovery"]["namespace"] == "odd.nws_alerts.latest"
    assert "'sql' AS reader" in source["discovery"]["discover_sql"]
    assert f"read_json_auto(''{SAMPLE_URL}'')" in source["discovery"]["discover_sql"]
    assert "unnest(features)" in source["discovery"]["discover_sql"]

    assert table["id"] == "active_alerts"
    assert table["ref"] == "odd.nws_alerts.latest.active_alerts"
    assert any("area=XX" in item for item in table["ask_for"])
    assert any("status, message_type" in item for item in table["ask_for"])
    assert any("limit returns HTTP 400" in warning for warning in table["warnings"])
    assert any("null geometry" in warning for warning in table["warnings"])
    assert any("area=AK" in warning for warning in table["warnings"])
    assert table["columns_hint"]["alert_id"].startswith("Alert URL and identifier")

    assert validation["id"] == table["ref"]
    assert validation["compare"] == "exact"
    assert validation["order_by"] == ["sent", "alert_id"]
    assert validation["limit"] == 5
    assert f"read_json_auto('{SAMPLE_URL}')" in validation["direct_sql"]
    assert "unnest(features)" in validation["direct_sql"]
    assert "CAST(f.properties.sent AS VARCHAR) AS sent" in validation["direct_sql"]
    assert f"SELECT {', '.join(VALIDATION_COLUMNS)}" in validation["odd_sql"]
    assert "FROM odd.nws_alerts.latest.active_alerts" in validation["odd_sql"]
    for sql in (validation["direct_sql"], validation["odd_sql"]):
        assert "ORDER BY sent DESC, alert_id" in sql
        assert "LIMIT 5" in sql

    for fragment in [
        "national weather service",
        "api.weather.gov",
        "user-agent",
        "live feed",
        "parameterized table arguments",
        "affected_zones",
        "timestamptz",
    ]:
        assert fragment in metadata


def test_nws_active_alerts_facade_sql_is_a_single_select_without_blocked_tokens() -> None:
    source = _load_source()
    discover_sql = source["discovery"]["discover_sql"]
    start = discover_sql.index("'SELECT f.id AS alert_id") + 1
    end = discover_sql.index("' AS path", start)
    facade_sql = discover_sql[start:end].replace("''", "'")

    assert ";" not in facade_sql
    assert facade_sql.lstrip().startswith("SELECT")
    tokens = {token.strip("(),").casefold() for token in facade_sql.split()}
    for blocked in ("attach", "load", "install", "create", "drop", "copy", "set", "pragma"):
        assert blocked not in tokens
    for column in FACADE_COLUMNS:
        assert f" AS {column}" in facade_sql


def test_nws_active_alerts_columns_hint_cover_facade_columns() -> None:
    source = _load_source()
    columns_hint = source["tables"][0]["columns_hint"]
    assert list(columns_hint) == FACADE_COLUMNS
    for column in VALIDATION_COLUMNS:
        assert column in columns_hint
