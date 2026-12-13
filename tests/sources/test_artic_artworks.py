from __future__ import annotations

import re
from pathlib import Path

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
API_URL = (
    "https://api.artic.edu/api/v1/artworks?ids=27992,111628,28560,6565,16568,20684"
    "&fields=id,title,artist_title,artist_id,date_start,date_end,department_title,"
    "is_public_domain,main_reference_number,place_of_origin&limit=10"
)
NATIVE_BLOCKED_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update",
    "delete", "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum",
    "checkpoint",
}


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == "artic.artworks")


def test_artic_artworks_declares_bounded_cc0_api_facade() -> None:
    source = _source()
    table = source["tables"][0]
    validation = table["validations"][0]
    discover_sql = source["discovery"]["discover_sql"]

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["authority"].startswith("Art Institute of Chicago")
    assert source["license_url"] == "https://api.artic.edu/docs/"
    assert "CC0" in source["attribution"]
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["release"]["latest"]["method"] == "static-artic-api-sample"
    assert source["discovery"]["namespace"] == "odd.artic.latest"

    assert table["id"] == "artworks"
    assert table["ref"] == "odd.artic.latest.artworks"
    assert all(isinstance(item, str) for item in table["warnings"])
    assert validation["id"] == table["ref"]
    assert validation["compare"] == "exact"
    assert validation["order_by"] == ["id"]
    assert validation["limit"] == 10

    # Direct read and facade must hit the exact same fixed, bounded URL.
    assert f"read_json_auto('{API_URL}')" in validation["direct_sql"]
    assert f"read_json_auto(''{API_URL}'')" in discover_sql
    assert "unnest(data)" in discover_sql
    assert "'sql' AS reader" in discover_sql
    assert "FROM odd.artic.latest.artworks" in validation["odd_sql"]
    assert "ORDER BY id" in validation["odd_sql"]


def test_artic_artworks_never_exposes_cc_by_description_field() -> None:
    source = _source()
    table = source["tables"][0]
    validation = table["validations"][0]
    for sql in (validation["direct_sql"], validation["odd_sql"], source["discovery"]["discover_sql"]):
        assert "description" not in sql
    assert "description" not in table["columns_hint"]
    assert any("CC BY 4.0" in item for item in table["warnings"])


def test_artic_artworks_discover_sql_passes_native_token_blocklist() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]
    tokens = set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower()))
    assert not tokens & NATIVE_BLOCKED_TOKENS
    assert ";" not in discover_sql.rstrip().rstrip(";")
