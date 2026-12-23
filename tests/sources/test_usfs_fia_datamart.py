from __future__ import annotations

import re
from pathlib import Path

import duckdb

from odd.registry import load_registry
from odd.source_coverage import classify_source, load_plan, source_categories


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "usfs.fia.datamart"
NAMESPACE = "odd.usfs_fia.latest"
BASE_URL = "https://apps.fs.usda.gov/fia/datamart/CSV/"
TABLES = ["plots", "trees", "species"]
PLOT_COLUMNS = [
    "CN", "PREV_PLT_CN", "STATECD", "INVYR", "UNITCD", "COUNTYCD", "PLOT", "PLOT_STATUS_CD", "MEASYEAR",
    "MEASMON", "MEASDAY", "REMPER", "KINDCD", "DESIGNCD", "LAT", "LON", "ELEV", "CYCLE", "SUBCYCLE",
    "P2PANEL", "INTENSITY",
]
TREE_COLUMNS = [
    "CN", "PLT_CN", "PREV_TRE_CN", "INVYR", "STATECD", "UNITCD", "COUNTYCD", "PLOT", "SUBP", "TREE",
    "CONDID", "STATUSCD", "SPCD", "SPGRPCD", "DIA", "HT", "ACTUALHT", "CR", "CCLCD", "TREECLCD", "AGENTCD",
    "DECAYCD", "MORTYR", "TPA_UNADJ", "VOLCFNET", "VOLCFGRS", "VOLBFNET", "DRYBIO_AG", "DRYBIO_BG",
    "CARBON_AG", "CARBON_BG",
]
# Subset of the 40 REF_SPECIES.csv columns used by the hints.
SPECIES_COLUMNS = [
    "SPCD", "COMMON_NAME", "GENUS", "SPECIES", "SCIENTIFIC_NAME", "SPECIES_SYMBOL", "SFTWD_HRDWD",
]
BLOCKED_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
    "getvariable", "current_setting", "duckdb_settings", "duckdb_secrets",
}


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _table(table_id: str) -> dict:
    return next(table for table in _source()["tables"] if table["id"] == table_id)


def _discover(release: str) -> list[tuple]:
    sql = _source()["discovery"]["discover_sql"].replace("{release}", release)
    return duckdb.connect().execute(sql).fetchall()


def test_usfs_fia_is_a_keyless_cc0_per_state_csv_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["license_url"] == "https://creativecommons.org/publicdomain/zero/1.0/"
    assert "https://doi.org/10.2737/RDS-2001-FIADB" in source["attribution"]
    assert source["release"]["latest"]["resolve_sql"].strip() == "SELECT 'ri' AS release;"
    assert source["release"]["latest"]["source_release"] == "RI"
    assert source["release"]["pinned"] == {"duckdb_setting": "usfs_fia_state", "example": "de"}
    assert source["discovery"]["namespace"] == NAMESPACE
    assert [table["id"] for table in source["tables"]] == TABLES
    assert [table["ref"] for table in source["tables"]] == [f"{NAMESPACE}.{table_id}" for table_id in TABLES]
    for key in ("description", "homepage", "tags", "topics", "coverage", "cadence", "ai", "duckdb"):
        assert key not in source, key


def test_usfs_fia_discover_sql_has_no_blocked_tokens() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]

    assert ";" not in discover_sql.rstrip().rstrip(";")
    tokens = set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower()))
    assert not tokens & BLOCKED_TOKENS


def test_usfs_fia_discovery_maps_a_state_release_to_its_datamart_files() -> None:
    for release, state in (("ri", "RI"), ("de", "DE"), ("CA", "CA")):
        rows = _discover(release)
        assert [(row[0], row[1]) for row in rows] == [("plots", "sql"), ("trees", "sql"), ("species", "read_csv")]
        paths = {row[0]: row[2] for row in rows}
        assert paths["plots"].startswith(f"SELECT {', '.join(PLOT_COLUMNS)} FROM read_csv('{BASE_URL}{state}_PLOT.csv'")
        assert paths["trees"].startswith(f"SELECT {', '.join(TREE_COLUMNS)} FROM read_csv('{BASE_URL}{state}_TREE.csv'")
        assert "types = {'CN': 'VARCHAR', 'PREV_PLT_CN': 'VARCHAR'}" in paths["plots"]
        assert "types = {'CN': 'VARCHAR', 'PLT_CN': 'VARCHAR', 'PREV_TRE_CN': 'VARCHAR', 'SPCD': 'INTEGER'}" in paths["trees"]
        assert paths["species"] == f"{BASE_URL}REF_SPECIES.csv"
        assert rows[2][4] == '{"header":true}'
        assert rows[0][4] is None and rows[1][4] is None


def test_usfs_fia_discovery_rejects_unknown_states() -> None:
    for release in ("zz", "ENTIRE", "latest", "x2025", "r'i"):
        assert _discover(release.replace("'", "''")) == []


def test_usfs_fia_plot_path_reads_a_datamart_shaped_file(tmp_path: Path) -> None:
    """CN keys stay VARCHAR and only the curated columns are exposed."""
    sample = tmp_path / "RI_PLOT.csv"
    extra = ["ECOSUBCD", "WATERCD"]
    header = PLOT_COLUMNS + extra
    row = {name: "1" for name in header}
    row.update({"CN": "815129901290487", "PREV_PLT_CN": "", "LAT": "42.006702", "LON": "-71.525263", "ECOSUBCD": "221Aa"})
    sample.write_text(",".join(header) + "\n" + ",".join(row[name] for name in header) + "\n", encoding="utf-8")
    path = _discover("ri")[0][2].replace(f"{BASE_URL}RI_PLOT.csv", str(sample))
    con = duckdb.connect()
    described = {name: dtype for name, dtype, *_ in con.execute(f"DESCRIBE {path}").fetchall()}
    assert list(described) == PLOT_COLUMNS
    assert described["CN"] == "VARCHAR"
    assert con.execute(f"SELECT CN, PREV_PLT_CN, LAT FROM ({path})").fetchall() == [("815129901290487", None, 42.006702)]


def test_usfs_fia_validation_pairs_are_pinned_to_state_files() -> None:
    expected = {
        "odd.usfs_fia.latest.plots": ("latest", "RI", "RI_PLOT.csv"),
        "odd.usfs_fia.de.plots": ("de", "DE", "DE_PLOT.csv"),
        "odd.usfs_fia.latest.trees": ("latest", "RI", "RI_TREE.csv"),
        "odd.usfs_fia.latest.species": ("latest", "RI", "REF_SPECIES.csv"),
    }
    seen = {}
    for table in _source()["tables"]:
        for validation in table["validations"]:
            seen[validation["id"]] = validation
    assert list(seen) == list(expected)
    for validation_id, (release, source_release, filename) in expected.items():
        validation = seen[validation_id]
        assert validation["release"] == release
        assert validation["source_release"] == source_release
        assert validation["compare"] == "exact"
        assert f"read_csv('{BASE_URL}{filename}', header = true" in validation["direct_sql"]
        assert "INSTALL httpfs; LOAD httpfs;" in validation["direct_sql"]
        assert validation["odd_sql"].startswith("LOAD open_data_duck;\nATTACH ':memory:' AS odd (TYPE open_data_duck);\n")
        assert f"FROM {validation_id}\n" in validation["odd_sql"]
        for sql in (validation["direct_sql"], validation["odd_sql"]):
            assert f"LIMIT {validation['limit']};" in sql


def test_usfs_fia_columns_hints_are_published_columns() -> None:
    published = {"plots": PLOT_COLUMNS, "trees": TREE_COLUMNS, "species": SPECIES_COLUMNS}
    for table_id, columns in published.items():
        hint = _table(table_id)["columns_hint"]
        assert set(hint) <= set(columns), table_id
        assert all(isinstance(value, str) for value in hint.values())


def test_usfs_fia_warnings_cover_fuzzing_estimates_size_and_keywords() -> None:
    plots = "\n".join(_table("plots")["warnings"]).casefold()
    assert "fuzzed" in plots
    assert "pop_*" in plots
    assert "304 mb" in plots
    assert 'odd.usfs_fia."or".plots' in plots

    trees = "\n".join(_table("trees")["warnings"]).casefold()
    assert "tpa_unadj" in trees
    assert "198 tree columns" in trees


def test_usfs_fia_list_items_are_strings() -> None:
    for table in _source()["tables"]:
        for key in ("ask_for", "warnings"):
            items = table[key]
            assert isinstance(items, list) and items
            assert all(isinstance(item, str) and item.strip() for item in items), (table["id"], key)


def test_usfs_fia_is_classified_as_us_environment() -> None:
    plan = load_plan(Path("docs/source-coverage.yml"))
    assert classify_source(SOURCE_ID, source_categories(SOURCE_ID), plan.classify) == ("environment", "us-national")
