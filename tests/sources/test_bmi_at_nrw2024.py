from __future__ import annotations

from pathlib import Path

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "bmi_at.nrw2024"
PARTIES = ["ÖVP", "SPÖ", "FPÖ", "GRÜNE", "NEOS", "BIER", "MFG", "BGE", "LMP", "GAZA", "KPÖ", "KEINE"]
RESULTS_COLUMNS = ["gkz", "gebietsname", "ebene", "wahlberechtigte", "abgegebene", "ungueltige", "gueltige", *PARTIES]
PARTY_RESULTS_COLUMNS = ["gkz", "gebietsname", "ebene", "gueltige", "partei", "stimmen", "anteil_prozent"]
PARTIES_COLUMNS = [
    "partei", "partei_name", "listenplatz_bund", "listenplatz_burgenland", "listenplatz_kaernten",
    "listenplatz_niederoesterreich", "listenplatz_oberoesterreich", "listenplatz_salzburg",
    "listenplatz_steiermark", "listenplatz_tirol", "listenplatz_vorarlberg", "listenplatz_wien",
]


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _tables() -> dict[str, dict]:
    return {table["id"]: table for table in _source()["tables"]}


def test_bmi_at_nrw2024_is_a_cc_by_source_on_data_gv_at() -> None:
    source = _source()

    assert source["source_type"] == "other"
    assert source["categories"] == ["elections"]
    assert source["license_url"] == "https://creativecommons.org/licenses/by/4.0/"
    assert "Bundesministerium für Inneres (BMI)" in source["attribution"]
    assert "CC BY 4.0" in source["attribution"]
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert list(_tables()) == ["results", "party_results", "parties"]


def test_bmi_at_nrw2024_stays_connector_blocked_while_data_gv_at_files_are_gone() -> None:
    # data.gv.at dropped its CKAN filestore (every /download/<file> path answers 404) when it
    # moved to piveau, so the source keeps its table metadata but must not expose a facade.
    source = _source()

    assert source["status"] == "connector-blocked"
    assert "discovery" not in source
    assert "release" not in source
    for table in source["tables"]:
        assert "ref" not in table
        assert "validations" not in table
        gone = [warning for warning in table["warnings"] if warning.startswith("Upstream gone")]
        assert len(gone) == 1
        assert "data.gv.at" in gone[0]
        assert "#1261" in gone[0]


def test_bmi_at_nrw2024_keeps_table_metadata_for_the_former_facades() -> None:
    tables = _tables()
    assert list(tables["results"]["columns_hint"]) == RESULTS_COLUMNS
    assert list(tables["party_results"]["columns_hint"]) == PARTY_RESULTS_COLUMNS
    assert list(tables["parties"]["columns_hint"]) == PARTIES_COLUMNS
    results_warnings = "\n".join(tables["results"]["warnings"])
    assert "up to five times" in results_warnings
    assert "postal votes" in results_warnings
    assert "not zero votes" in results_warnings

    for table in tables.values():
        assert table["ask_for"]
        assert table["rows_basis"] == "full"
        assert table["rows_estimate"] > 0
