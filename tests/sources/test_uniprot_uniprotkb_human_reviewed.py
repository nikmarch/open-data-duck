from __future__ import annotations

import json
import re
from pathlib import Path

import duckdb

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "uniprot.uniprotkb.human-reviewed"
NAMESPACE = "odd.uniprot.latest"
TABLE_REF = f"{NAMESPACE}.human_reviewed_proteins"
STREAM_URL = (
    "https://rest.uniprot.org/uniprotkb/stream?query=reviewed:true+AND+organism_id:9606"
    "&format=tsv&fields=accession,id,gene_names,protein_name,organism_id,length,reviewed"
)
EXPECTED_COLUMNS = {
    "Entry": "VARCHAR",
    "Entry Name": "VARCHAR",
    "Gene Names": "VARCHAR",
    "Protein names": "VARCHAR",
    "Organism (ID)": "BIGINT",
    "Length": "BIGINT",
    "Reviewed": "VARCHAR",
}
BLOCKED_SOURCE_SQL_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
}


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def test_uniprot_is_a_cc_by_latest_rest_tsv_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["license_url"] == "https://www.uniprot.org/help/license"
    assert "UniProt Consortium" in source["authority"]
    assert "CC BY 4.0" in source["attribution"]
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["release"]["latest"]["url"] == STREAM_URL
    assert source["discovery"]["namespace"] == NAMESPACE
    assert [table["id"] for table in source["tables"]] == ["human_reviewed_proteins"]


def test_uniprot_validation_pair_matches_issue() -> None:
    table = _source()["tables"][0]
    validation = table["validations"][0]

    assert table["ref"] == TABLE_REF
    assert validation["id"] == TABLE_REF
    assert validation["release"] == "latest"
    assert validation["compare"] == "exact"
    assert validation["order_by"] == ["Entry"]
    assert validation["limit"] == 5
    assert "rest.uniprot.org/uniprotkb/search?" in validation["direct_sql"]
    assert "gene_exact:TP53" in validation["direct_sql"]
    assert "delim = '\\t', header = true" in validation["direct_sql"]
    assert f"FROM {TABLE_REF}" in validation["odd_sql"]
    assert "read_csv" not in validation["odd_sql"]
    for sql_field in ("direct_sql", "odd_sql"):
        assert "WHERE \"Entry\" = 'P04637'" in validation[sql_field]
        assert 'ORDER BY "Entry"' in validation[sql_field]
        assert "LIMIT 5" in validation[sql_field]


def test_uniprot_discovery_is_bounded_and_pins_tsv_schema() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]

    # Executing discovery is offline: it only returns the reader row.
    row = duckdb.connect().execute(discover_sql).fetchone()
    assert row is not None
    name, reader, path, layer, reader_options = row
    assert (name, reader, path, layer) == ("human_reviewed_proteins", "read_csv", STREAM_URL, None)
    assert "reviewed:true" in path
    assert "organism_id:9606" in path

    options = json.loads(reader_options)
    assert options["delim"] == "\t"
    assert options["header"] is True
    assert options["columns"] == EXPECTED_COLUMNS

    # The native source-SQL validator tokenizes on non-alphanumerics, ignoring string literals.
    tokens = set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower()))
    assert not tokens & BLOCKED_SOURCE_SQL_TOKENS
    assert discover_sql.count(";") == 1


def test_uniprot_columns_hint_and_warnings_match_facade() -> None:
    table = _source()["tables"][0]

    assert set(table["columns_hint"]) == set(EXPECTED_COLUMNS)
    warnings = "\n".join(table["warnings"]).casefold()
    assert "never stream the whole of uniprotkb" in warnings
    assert "20,429" in warnings
    assert "cc by 4.0" in warnings
