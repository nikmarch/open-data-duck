from __future__ import annotations

import json
import re
from pathlib import Path

import duckdb
import pytest

from odd.registry import load_registry
from odd.source_coverage import classify_source, load_plan, source_categories


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "faostat.bulk"
NAMESPACE = "odd.faostat.latest"
BASE_URL = "https://bulks-faostat.fao.org/production/"
FILES = {
    "production_crops_livestock": "Production_Crops_Livestock_E_All_Data_(Normalized)",
    "exchange_rates": "Exchange_rate_E_All_Data_(Normalized)",
}
CITATIONS = {
    "production_crops_livestock": ("Production: Crops and livestock products", "QCL"),
    "exchange_rates": ("Prices: Exchange rates", "PE"),
}
THIRD_PARTY_TERMS = {
    "production_crops_livestock": {
        "Eurostat": "https://ec.europa.eu/eurostat/help/copyright-notice",
        "OIV": "https://www.oiv.int/terms-and-condition",
    },
    "exchange_rates": {
        "IMF": "https://www.imf.org/en/about/copyright-and-terms",
        "UNSD": "https://data.un.org/Host.aspx?Content=UNdataUse",
    },
}
BLOCKED_TOKENS = {
    "alter", "attach", "call", "checkpoint", "copy", "create", "delete", "detach", "drop",
    "export", "import", "insert", "install", "load", "pragma", "reset", "set", "update", "vacuum",
}


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _tables() -> dict[str, dict]:
    return {table["id"]: table for table in _source()["tables"]}


def _discovered() -> dict[str, tuple]:
    rows = duckdb.connect().execute(_source()["discovery"]["discover_sql"]).fetchall()
    return {row[0]: row[1:] for row in rows}


def test_faostat_is_a_global_zipfs_source() -> None:
    source = _source()
    assert source["status"] == "candidate"
    assert source["requirements"]["duckdb_extensions"] == ["httpfs", {"name": "zipfs", "repository": "community"}]
    assert source["discovery"]["namespace"] == NAMESPACE
    assert list(_tables()) == list(FILES)

    plan = load_plan(Path("docs/source-coverage.yml"))
    assert classify_source(SOURCE_ID, source_categories(SOURCE_ID), plan.classify) == ("agriculture-food", "global")


@pytest.mark.parametrize("table_id", FILES)
def test_faostat_every_table_states_the_licence_conditions(table_id: str) -> None:
    warnings = _tables()[table_id]["warnings"]
    licence = next(item for item in warnings if item.startswith("Licence:"))
    assert "CC BY 4.0" in licence
    assert "https://www.fao.org/contact-us/terms/db-terms-of-use/en/" in licence
    assert "No commercial promotion:" in licence
    assert "No endorsement:" in licence

    dataset, code = CITATIONS[table_id]
    citation = next(item for item in warnings if item.startswith("Required citation"))
    fixed = f"{dataset}. Accessed on [DD Month YYYY]. https://www.fao.org/faostat/en/#data/{code}. Licence: CC-BY-4.0."
    assert re.search(r'"FAO\. \d{4}\. FAOSTAT: ' + re.escape(fixed) + '"', citation)

    third_party = next(item for item in warnings if item.startswith("Third-party data:"))
    for owner, terms_url in THIRD_PARTY_TERMS[table_id].items():
        assert owner in third_party
        assert terms_url in third_party
    assert any("OIV" in item and "non-commercial with no redistribution" in item for item in warnings)


def test_faostat_discovery_is_safe_and_types_every_column() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]
    assert not set(re.findall(r"[a-z0-9]+", discover_sql.lower())) & BLOCKED_TOKENS
    discovered = _discovered()
    assert list(discovered) == list(FILES)
    for table_id, (reader, path, layer, options) in discovered.items():
        name = FILES[table_id]
        assert (reader, layer) == ("read_csv", None)
        assert path == f"zip://{BASE_URL}{name}.zip/{name}.csv"
        assert list(json.loads(options)["columns"]) == list(_tables()[table_id]["columns_hint"])


def test_faostat_reader_options_keep_code_apostrophes_and_null_values(tmp_path: Path) -> None:
    options = json.loads(_discovered()["production_crops_livestock"][3])
    sample = tmp_path / "qcl.csv"
    sample.write_text(
        ",".join(options["columns"]) + "\n"
        '"2","\'004","Afghanistan","221","\'01371","Almonds, in shell","5312","Area harvested","1961","1961","ha","0.000000","A",\n'
        '"2","\'004","Afghanistan","221","\'01371","Almonds, in shell","5412","Yield","1961","1961","kg/ha","","M",\n'
    )
    columns = ", ".join(f"'{name}': '{kind}'" for name, kind in options["columns"].items())
    rows = duckdb.connect().execute(
        f"FROM read_csv(?, header = ?, delim = ?, quote = ?, escape = ?, columns = {{{columns}}})",
        [str(sample), options["header"], options["delim"], options["quote"], options["escape"]],
    ).fetchall()
    key = (2, "'004", "Afghanistan", 221, "'01371", "Almonds, in shell")
    assert rows == [
        (*key, 5312, "Area harvested", 1961, 1961, "ha", 0.0, "A", None),
        (*key, 5412, "Yield", 1961, 1961, "kg/ha", None, "M", None),
    ]


@pytest.mark.parametrize("table_id", FILES)
def test_faostat_validation_pair_compares_the_same_rows(table_id: str) -> None:
    table = _tables()[table_id]
    ref = f"{NAMESPACE}.{table_id}"
    assert table["ref"] == ref
    assert table["rows_estimate"] > 0
    (validation,) = table["validations"]
    assert validation["id"] == ref
    assert validation["compare"] == "exact"
    assert _discovered()[table_id][1] in validation["direct_sql"]
    assert f"FROM {ref}\n" in validation["odd_sql"]
    assert validation["direct_sql"].split("WHERE")[1] == validation["odd_sql"].split("WHERE")[1]


def test_faostat_warns_about_the_china_aggregate_below_5000() -> None:
    warnings = " ".join(_tables()["production_crops_livestock"]["warnings"])
    assert '"Area Code" < 5000 AND "Area Code" <> 351' in warnings
