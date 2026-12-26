from __future__ import annotations

import json
import re
from pathlib import Path

import duckdb

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "hatvp.agora"
NAMESPACE = "odd.hatvp_agora.latest"
ZIP_URL = "https://www.hatvp.fr/agora/opendata/csv/Vues_Separees_CSV.zip"
LIST_URL = "https://www.hatvp.fr/livraison/opendata/liste.csv"
BLOCKED_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
    "getvariable", "current_setting", "duckdb_settings", "duckdb_secrets",
}
ZIP_MEMBERS = {
    "organisations": "1_informations_generales.csv",
    "reporting_years": "15_exercices.csv",
    "activities": "8_objets_activites.csv",
    "actions": "10_actions_menees.csv",
    "public_officials_targeted": "13_ministeres_aai_api.csv",
}
TABLE_IDS = [*ZIP_MEMBERS, "declarations"]
# Upstream keeps camelCase on a few columns; the facade keeps them verbatim.
CAMEL_CASE_COLUMNS = {
    "organisations": ["dateCessation", "motifDesinscription", "motivationDesinscription", "nom_usage_HATVP",
                      "sigle_HATVP", "categorieOrganisation_notifSansChiffreAffaire"],
    "reporting_years": ["publicationCourante_dispenseDeclaration", "publicationCourante_activitesRIE",
                        "publicationCourante_dateLd", "exercice_sans_CA"],
}


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _tables() -> dict[str, dict]:
    return {table["id"]: table for table in _source()["tables"]}


def _discovery_rows() -> dict[str, tuple]:
    discover_sql = _source()["discovery"]["discover_sql"]
    rows = duckdb.connect().execute(discover_sql.rstrip().rstrip(";")).fetchall()
    return {row[0]: row for row in rows}


def _columns(table_id: str) -> dict[str, str]:
    return json.loads(_discovery_rows()[table_id][4])["columns"]


def test_hatvp_agora_is_a_floating_licence_ouverte_zipfs_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["categories"] == ["elections", "finance-fiscal"]
    assert source["geography"] == [{"level": "country", "code": "FR"}]
    assert source["requirements"] == {
        "duckdb_extensions": ["httpfs", {"name": "zipfs", "repository": "community"}]
    }
    assert source["license_url"] == "https://www.etalab.gouv.fr/licence-ouverte-open-licence/"
    assert "Haute Autorité pour la transparence de la vie publique" in source["attribution"]
    assert "Licence Ouverte" in source["attribution"]
    assert "hatvp.fr/open-data" in source["attribution"]
    assert source["release"]["latest"]["method"] == "static-zip-member"
    assert source["release"]["latest"]["url"] == ZIP_URL
    assert "source_release" not in source["release"]["latest"]
    assert source["discovery"]["namespace"] == NAMESPACE
    assert [table["id"] for table in source["tables"]] == TABLE_IDS
    for legacy_field in ("duckdb", "description", "homepage", "ai", "tags", "topics"):
        assert legacy_field not in source


def test_hatvp_agora_discovery_is_safe_and_lists_every_table_once() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]

    tokens = set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower()))
    assert not tokens & BLOCKED_TOKENS
    # The native validator rejects a literal semicolon anywhere, so the
    # delimiter must be spelled chr(59) and the only ';' ends the statement.
    assert discover_sql.count(";") == 1
    assert discover_sql.rstrip().endswith(";")
    assert "chr(59)" in discover_sql

    rows = _discovery_rows()
    assert list(rows) == TABLE_IDS
    for table_id, (name, reader, path, layer, reader_options) in rows.items():
        assert (name, reader, layer) == (table_id, "read_csv", None)
        if table_id in ZIP_MEMBERS:
            assert path == f"zip://{ZIP_URL}/Vues_Separees/{ZIP_MEMBERS[table_id]}"
        else:
            assert path == LIST_URL
        options = json.loads(reader_options)
        assert options["delim"] == ";"
        assert options["quote"] == '"'
        assert options["escape"] == '"'
        assert options["header"] is True
        assert set(options) == {"delim", "quote", "escape", "header", "columns"}
        assert options["columns"]


def test_hatvp_agora_pins_every_column_and_keeps_upstream_names() -> None:
    columns = {table_id: _columns(table_id) for table_id in TABLE_IDS}

    assert len(columns["organisations"]) == 24
    assert len(columns["reporting_years"]) == 22
    assert len(columns["activities"]) == 5
    assert len(columns["actions"]) == 3
    assert len(columns["public_officials_targeted"]) == 4
    assert len(columns["declarations"]) == 16

    for table_id, camel_columns in CAMEL_CASE_COLUMNS.items():
        for column in camel_columns:
            assert column in columns[table_id], (table_id, column)

    # Join keys share one type across the views.
    assert columns["organisations"]["representants_id"] == "BIGINT"
    assert columns["reporting_years"]["representants_id"] == "BIGINT"
    assert columns["reporting_years"]["exercices_id"] == "BIGINT"
    assert columns["activities"]["exercices_id"] == "BIGINT"
    assert columns["activities"]["activite_id"] == "BIGINT"
    assert columns["actions"]["action_representation_interet_id"] == "BIGINT"
    assert columns["public_officials_targeted"]["action_representation_interet_id"] == "BIGINT"

    # Identifiers that look numeric stay text: SIREN / RNA / HATVP ids and codes.
    assert columns["organisations"]["identifiant_national"] == "VARCHAR"
    assert columns["organisations"]["code_postal"] == "VARCHAR"
    assert columns["declarations"]["departement"] == "VARCHAR"
    assert columns["declarations"]["id_origine"] == "VARCHAR"
    # Bands are text with numeric bounds; the open-ended upper bounds hold +inf.
    assert columns["reporting_years"]["montant_depense"] == "VARCHAR"
    assert columns["reporting_years"]["chiffre_affaires"] == "VARCHAR"
    assert columns["reporting_years"]["montant_depense_inf"] == "BIGINT"
    assert columns["reporting_years"]["montant_depense_sup"] == "DOUBLE"
    assert columns["reporting_years"]["ca_inf"] == "BIGINT"
    assert columns["reporting_years"]["ca_sup"] == "DOUBLE"
    assert columns["reporting_years"]["nombre_salaries"] == "DOUBLE"
    assert columns["reporting_years"]["publicationCourante_dateLd"] == "VARCHAR"
    for column in ("date_debut", "date_fin", "date_publication"):
        assert columns["reporting_years"][column] == "DATE"
    for column in ("derniere_publication_activite", "date_premiere_publication"):
        assert columns["organisations"][column] == "TIMESTAMP"
    assert columns["organisations"]["dateCessation"] == "DATE"
    assert columns["activities"]["date_publication_activite"] == "DATE"
    assert columns["declarations"]["date_publication"] == "DATE"
    assert columns["declarations"]["date_depot"] == "DATE"


def test_hatvp_agora_tables_have_hints_rows_and_floating_validation_pairs() -> None:
    tables = _tables()

    for table_id, table in tables.items():
        assert table["ref"] == f"{NAMESPACE}.{table_id}"
        assert table["rows_estimate"] > 0
        assert re.fullmatch(r"\d{4}-\d{2}-\d{2}", str(table["rows_as_of"]))
        assert table["rows_basis"] == "full"
        assert list(table["columns_hint"]) == list(_columns(table_id)), table_id
        assert table["ask_for"]
        assert any("limit" in item for item in table["ask_for"])
        assert table["warnings"]
        [validation] = table["validations"]
        assert validation["id"] == table["ref"]
        assert validation["release"] == "latest"
        assert validation["source_release_floats"] is True
        assert validation["compare"] == "exact"
        assert validation["order_by"]
        assert validation["limit"] >= 5
        assert f"FROM {table['ref']}" in validation["odd_sql"]
        assert "read_csv" not in validation["odd_sql"]
        assert "zipfs" not in validation["odd_sql"]
        assert "INSTALL httpfs" in validation["direct_sql"]
        assert "delim = ';', quote = '\"', escape = '\"', header = true" in validation["direct_sql"]
        for column, column_type in _columns(table_id).items():
            assert f"'{column}': '{column_type}'" in validation["direct_sql"], (table_id, column)

    for table_id, member in ZIP_MEMBERS.items():
        [validation] = tables[table_id]["validations"]
        assert f"'zip://{ZIP_URL}/Vues_Separees/{member}'" in validation["direct_sql"]
        assert "INSTALL zipfs FROM community" in validation["direct_sql"]
    [validation] = tables["declarations"]["validations"]
    assert f"'{LIST_URL}'" in validation["direct_sql"]
    assert "zipfs" not in validation["direct_sql"]

    # Nightly regeneration: validation filters stay on closed years so late
    # filings do not move the compared rows between the two reads.
    assert "WHERE annee_debut BETWEEN 2019 AND 2023" in tables["reporting_years"]["validations"][0]["odd_sql"]
    assert "BETWEEN DATE '2018-01-01' AND DATE '2022-12-31'" in tables["activities"]["validations"][0]["odd_sql"]
    assert "BETWEEN DATE '2023-01-01' AND DATE '2023-12-31'" in tables["declarations"]["validations"][0]["odd_sql"]
    assert "< TIMESTAMP '2018-01-01 00:00:00'" in tables["organisations"]["validations"][0]["odd_sql"]


def test_hatvp_agora_warnings_cover_bands_snapshots_joins_and_personal_data() -> None:
    tables = _tables()

    organisations = "\n".join(tables["organisations"]["warnings"]).casefold()
    assert "nightly" in organisations
    assert "identifiant_national" in organisations
    assert "siren" in organisations
    assert "motifdesinscription" in organisations
    assert "camelcase" in organisations
    assert "zipfs" in organisations

    reporting_years = "\n".join(tables["reporting_years"]["warnings"])
    assert "bands" in reporting_years
    assert "montant_depense_inf" in reporting_years
    assert "+infinity" in reporting_years
    assert "isfinite" in reporting_years
    assert "Late filings" in reporting_years
    assert "annee_debut <> annee_fin" in reporting_years
    assert "strptime" in reporting_years

    activities = "\n".join(tables["activities"]["warnings"])
    assert "ILIKE" in activities
    assert "reporting_years (exercices_id)" in activities
    assert "identifiant_fiche" in activities

    for table_id in ("actions", "public_officials_targeted"):
        warnings = "\n".join(tables[table_id]["warnings"])
        assert "count(DISTINCT action_representation_interet_id)" in warnings
        assert "Nightly snapshot" in warnings
    assert "trim(departement_ministeriel)" in "\n".join(tables["public_officials_targeted"]["warnings"])

    declarations = "\n".join(tables["declarations"]["warnings"])
    assert "index of declarations, not their content" in declarations
    assert "Personal data" in declarations
    assert "statut_publication = 'Livrée'" in declarations
    assert "prefecture" in declarations

    ask_for = "\n".join(tables["organisations"]["ask_for"]).casefold()
    assert "siren" in ask_for
    assert "label_categorie_organisation" in ask_for
    ask_for = "\n".join(tables["reporting_years"]["ask_for"]).casefold()
    assert "annee_debut" in ask_for
    assert "montant_depense_inf" in ask_for
