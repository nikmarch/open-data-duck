from __future__ import annotations

import re
from pathlib import Path

import duckdb

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "politie.misdrijven"
NAMESPACE = "odd.politie.latest"
BASE_URL = "https://dataderden.cbs.nl/ODataApi/odata/47022NED"
TABLE_URLS = {
    "registered_crimes_monthly": (
        f"{BASE_URL}/TypedDataSet?$filter=WijkenEnBuurten%20eq%20%27GM0363%20%20%20%20%27%20and%20"
        "SoortMisdrijf%20eq%20%270.0.0%20%27%20and%20substring(Perioden,0,4)%20eq%20%272025%27&$format=json"
    ),
    "crime_types": f"{BASE_URL}/SoortMisdrijf?$format=json",
    "areas": f"{BASE_URL}/WijkenEnBuurten?$format=json",
}
BLOCKED_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
    "getvariable", "current_setting", "duckdb_settings", "duckdb_secrets",
}


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _discovery_rows() -> list[tuple]:
    discover_sql = _source()["discovery"]["discover_sql"]
    return duckdb.connect().execute(discover_sql.rstrip().rstrip(";")).fetchall()


def test_politie_misdrijven_is_a_cc_by_get_only_odata_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert "CC BY 4.0" in source["attribution"]
    assert "47022NED" in source["attribution"]
    assert "creativecommons.org/licenses/by/4.0" in source["license_url"]
    assert source["discovery"]["namespace"] == NAMESPACE
    assert [table["id"] for table in source["tables"]] == ["registered_crimes_monthly", "crime_types", "areas"]
    for legacy_field in ("duckdb", "description", "homepage", "ai", "tags", "topics"):
        assert legacy_field not in source


def test_politie_misdrijven_validation_pairs_download_whole_files_and_use_facades() -> None:
    # GET-only API: HEAD returns 404. The source declares it; the facade needs no SET (#1434).
    assert _source()["discovery"]["force_download"] is True
    for table in _source()["tables"]:
        [validation] = table["validations"]
        assert table["ref"] == f"{NAMESPACE}.{table['id']}"
        assert validation["id"] == table["ref"]
        assert validation["compare"] == "exact"
        assert f"read_json_auto('{TABLE_URLS[table['id']]}')" in validation["direct_sql"]
        assert f"FROM {table['ref']}" in validation["odd_sql"]
        assert "read_json" not in validation["odd_sql"]
        assert "SET force_download = true;" in validation["direct_sql"]
        assert "force_download" not in validation["odd_sql"]
        assert not any("force_download" in warning for warning in table["warnings"])


def test_politie_misdrijven_discovery_is_safe_and_bounded() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]

    tokens = set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower()))
    assert not tokens & BLOCKED_TOKENS
    assert discover_sql.count(";") == 1

    rows = _discovery_rows()
    assert [(name, reader) for name, reader, _ in rows] == [
        ("registered_crimes_monthly", "sql"),
        ("crime_types", "sql"),
        ("areas", "sql"),
    ]
    for name, _, path in rows:
        assert f"read_json_auto('{TABLE_URLS[name]}')" in path
        assert ";" not in path
    # The 10,000-record API cap means the fact table must stay filtered.
    assert "$filter=" in rows[0][2]


def test_politie_misdrijven_discovery_paths_flatten_and_trim_odata_fixture(tmp_path: Path) -> None:
    fixtures = {
        "registered_crimes_monthly": (
            '{"odata.metadata":"x","value":[{"ID":1,"SoortMisdrijf":"0.0.0 ",'
            '"WijkenEnBuurten":"GM0363    ","Perioden":"2025MM01","GeregistreerdeMisdrijven_1":6075}]}'
        ),
        "crime_types": (
            '{"odata.metadata":"x","value":[{"Key":"0.0.0 ","Title":"Totaal misdrijven",'
            '"Description":null,"CategoryGroupID":null}]}'
        ),
        "areas": (
            '{"odata.metadata":"x","value":[{"Key":"GM0363    ","Title":"Amsterdam",'
            '"Description":null,"Municipality":"","DetailRegionCode":""}]}'
        ),
    }
    tables = {table["id"]: table for table in _source()["tables"]}
    for name, _, path in _discovery_rows():
        fixture = tmp_path / f"{name}.json"
        fixture.write_text(fixtures[name], encoding="utf-8")
        relation = duckdb.connect().execute(path.replace(TABLE_URLS[name], str(fixture)))
        columns = [column[0] for column in relation.description]
        row = relation.fetchone()
        assert row is not None
        # Every columns_hint key is a real facade column (the canary checks them).
        assert set(tables[name]["columns_hint"]) <= set(columns)
        assert all(column == column.lower() for column in columns)
        record = dict(zip(columns, row))
        if name == "registered_crimes_monthly":
            assert (
                record["soort_misdrijf"],
                record["wijken_en_buurten"],
                record["perioden"],
                record["geregistreerde_misdrijven"],
            ) == ("0.0.0", "GM0363", "2025MM01", 6075)
        elif name == "crime_types":
            assert (record["soort_misdrijf"], record["title"]) == ("0.0.0", "Totaal misdrijven")
        else:
            assert (record["wijken_en_buurten"], record["title"]) == ("GM0363", "Amsterdam")


def test_politie_misdrijven_warnings_cover_api_pitfalls() -> None:
    [fact] = [table for table in _source()["tables"] if table["id"] == "registered_crimes_monthly"]
    warnings = "\n".join(fact["warnings"]).casefold()

    assert "fixed bounded" in warnings
    assert "10,000" in warnings
    assert "space-padded" in warnings
    assert "annual" in warnings
    assert "2018" in warnings
    assert "83648ned" in warnings
