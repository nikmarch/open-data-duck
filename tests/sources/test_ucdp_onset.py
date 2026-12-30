from __future__ import annotations

import json
import re
from pathlib import Path

import duckdb

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "ucdp.onset"
NAMESPACE = "odd.ucdp_onset.x25_1"
BASE_URL = "https://ucdp.uu.se/downloads/onset/ucdp-"
PATHS = {
    f"{kind}_{level}_onset": f"{BASE_URL}{kind}-{level.replace('_', '-')}-onset-251.csv"
    for kind in ("intrastate", "interstate")
    for level in ("country", "conflict", "country_multiple")
}
GAPS = (1, 2, 3, 5, 10, 20)
BLOCKED_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
    "getvariable", "current_setting", "duckdb_settings", "duckdb_secrets",
}


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _discovery_rows() -> dict[str, tuple]:
    discover_sql = _source()["discovery"]["discover_sql"]
    rows = duckdb.connect().execute(discover_sql.rstrip().rstrip(";")).fetchall()
    return {row[0]: row for row in rows}


def test_ucdp_onset_is_a_pinned_cc_by_csv_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["license_url"] == "https://creativecommons.org/licenses/by/4.0/"
    for part in ("version 25.1", "Gleditsch", "Davies"):
        assert part in source["attribution"]
    assert source["release"]["latest"]["url"] == PATHS["intrastate_country_onset"]
    assert source["discovery"]["namespace"] == NAMESPACE
    assert [table["id"] for table in source["tables"]] == list(PATHS)


def test_ucdp_onset_validation_pairs_read_the_same_files_as_the_facade() -> None:
    rows = _discovery_rows()
    for table in _source()["tables"]:
        [validation] = table["validations"]

        assert table["ref"] == f"{NAMESPACE}.{table['id']}"
        assert validation["id"] == table["ref"]
        assert validation["compare"] == "exact"
        assert f"'{PATHS[table['id']]}'" in validation["direct_sql"]
        assert "nullstr = ['', ' ']" in validation["direct_sql"]
        assert f"FROM {table['ref']}" in validation["odd_sql"]
        for column, column_type in json.loads(rows[table["id"]][4])["columns"].items():
            assert f"'{column}': '{column_type}'" in validation["direct_sql"]


def test_ucdp_onset_discovery_is_safe_and_types_blank_cells() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]
    assert not set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower())) & BLOCKED_TOKENS
    assert discover_sql.count(";") == 1

    rows = _discovery_rows()
    assert set(rows) == set(PATHS)
    for name, (_, reader, path, layer, raw_options) in rows.items():
        options = json.loads(raw_options)
        columns = options["columns"]
        assert (reader, path, layer) == ("read_csv", PATHS[name], None)
        # year_prev is a single space on rows without an onset; it must become NULL, not text.
        assert options["nullstr"] == ["", " "]
        assert columns["year_prev"] == "BIGINT"
        assert all(columns[f"onset{gap}"] == "BIGINT" for gap in GAPS)
        # Country-level files list several ids per cell ('227 251 347 '); the others hold one id.
        is_list = name.endswith("_country_onset")
        assert columns["conflict_ids"] == ("VARCHAR" if is_list else "BIGINT")


def test_ucdp_onset_hints_match_reader_and_warn_about_traps() -> None:
    rows = _discovery_rows()
    for table in _source()["tables"]:
        assert list(table["columns_hint"]) == list(json.loads(rows[table["id"]][4])["columns"])

        warnings = "\n".join(table["warnings"])
        for trap in ("onset1 = 1", "1815", "25.1", "Gleditsch-Ward", "1946"):
            assert trap in warnings
        if table["id"].endswith("_country_onset"):
            assert "Do not read newconf as a brand-new conflict" in warnings
        else:
            assert "several rows in one year" in warnings
        if table["id"].endswith("_multiple_onset"):
            assert "newconf = 1 does not imply onset1 = 1" in warnings
