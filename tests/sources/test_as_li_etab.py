from __future__ import annotations

from pathlib import Path

import duckdb

from odd.registry import load_registry

NAMESPACE = "odd.as_li.latest"
# table id -> (eTab table, PxWeb dimension codes)
TABLES = {
    "population_by_age_sex_citizenship": ("211.006.px", ["Jahr", "Altersjahr", "Geschlecht", "Staatsbürgerschaft"]),
    "employed_persons_by_residence_age_sex": (
        "281.004.px",
        ["Jahr", "Voll- /Teilzeit", "Wohnsitz", "Altersklasse", "Geschlecht"],
    ),
}


def _source() -> dict:
    registry = load_registry(Path("registry/sources.yml"))
    return next(source for source in registry["sources"] if source["id"] == "as_li.etab")


def test_source_is_cc_by_liechtenstein() -> None:
    source = _source()
    assert source["status"] == "candidate"
    assert source["geography"] == [{"level": "country", "code": "LI"}]
    assert source["attribution"].endswith("CC BY 4.0")
    assert [table["id"] for table in source["tables"]] == list(TABLES)


def test_discovery_reads_whole_tables_and_takes_labels_from_metadata() -> None:
    rows = duckdb.connect().execute(_source()["discovery"]["discover_sql"]).fetchall()
    assert [row[0] for row in rows] == list(TABLES)
    for name, reader, path in rows:
        px_table, dimensions = TABLES[name]
        assert reader == "sql"
        # One metadata GET and one POST on the same table URL.
        assert path.count(f"/{px_table}'") == 2
        assert path.count('"filter":"all"') == len(dimensions)
        for code in dimensions:
            assert f'{{"code":"{code}","selection"' in path
            # Codes are positions (the newest year is always '0' in 211.006), so
            # every dimension must be joined to its label.
            assert f".variable = '{code}'" in path


def test_warnings_name_the_publisher_errors() -> None:
    population, employment = ("\n".join(table["warnings"]) for table in _source()["tables"])
    assert "Publisher error in 2019" in population and "'Other EEA'" in population
    assert "Publisher error in 2023" in employment and "'Germany'" in employment
