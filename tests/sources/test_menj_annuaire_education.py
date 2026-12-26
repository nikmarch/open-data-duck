from __future__ import annotations

import re
from pathlib import Path

import duckdb

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "menj.annuaire-education"
NAMESPACE = "odd.menj.latest"
REF = f"{NAMESPACE}.establishments"
EXPORT_URL = "https://data.education.gouv.fr/api/explore/v2.1/catalog/datasets/fr-en-annuaire-education/exports/parquet"
# The direct side reads a département-bounded ODSQL export (Paris, about 2 s);
# the facade reads the full export (about 13 s) and filters in SQL.
PARIS_URL = f"{EXPORT_URL}?where=code_departement%3D%22075%22"
LICENSE_URL = "https://www.etalab.gouv.fr/wp-content/uploads/2017/04/ETALAB-Licence-Ouverte-v2.0.pdf"

# Upstream field order of the 71-column dataset minus the dropped position geometry.
COLUMNS = [
    "identifiant_de_l_etablissement", "nom_etablissement", "type_etablissement", "statut_public_prive",
    "adresse_1", "adresse_2", "adresse_3", "code_postal", "code_commune", "nom_commune",
    "code_departement", "code_academie", "code_region", "ecole_maternelle", "ecole_elementaire",
    "voie_generale", "voie_technologique", "voie_professionnelle", "telephone", "fax", "web", "mail",
    "restauration", "hebergement", "ulis", "apprentissage", "segpa", "section_arts", "section_cinema",
    "section_theatre", "section_sport", "section_internationale", "section_europeenne",
    "lycee_agricole", "lycee_militaire", "lycee_des_metiers", "post_bac",
    "appartenance_education_prioritaire", "greta", "siren_siret", "fiche_onisep",
    "type_contrat_prive", "libelle_departement", "libelle_academie", "libelle_region",
    "coordx_origine", "coordy_origine", "epsg_origine", "nom_circonscription", "latitude", "longitude",
    "precision_localisation", "date_ouverture", "date_maj_ligne", "etat", "ministere_tutelle",
    "multi_uai", "rpi_concentre", "rpi_disperse", "code_nature", "libelle_nature",
    "code_type_contrat_prive", "pial", "etablissement_mere", "type_rattachement_etablissement_mere",
    "code_circonscription", "code_zone_animation_pedagogique", "libelle_zone_animation_pedagogique",
    "code_bassin_formation", "libelle_bassin_formation",
]
BIGINT_FLAGS = ["ecole_maternelle", "ecole_elementaire", "restauration", "hebergement", "ulis", "multi_uai", "rpi_concentre"]
TEXT_FLAGS = [
    "voie_generale", "voie_technologique", "voie_professionnelle", "apprentissage", "segpa",
    "section_arts", "section_cinema", "section_theatre", "section_sport", "section_internationale",
    "section_europeenne", "lycee_agricole", "lycee_militaire", "lycee_des_metiers", "post_bac", "greta",
]
# Native ValidateSourceControlledSql tokenizes on non-alphanumerics and rejects these.
BLOCKED_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
    "getvariable", "current_setting", "duckdb_settings", "duckdb_secrets",
}


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _table() -> dict:
    (table,) = _source()["tables"]
    return table


def _discovered_path() -> str:
    sql = _source()["discovery"]["discover_sql"]
    ((name, reader, path),) = duckdb.connect().execute(sql).fetchall()
    assert (name, reader) == ("establishments", "sql")
    return path


def test_menj_annuaire_is_a_licence_ouverte_opendatasoft_parquet_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "parquet"
    assert source["categories"] == ["education", "boundaries-places"]
    assert source["geography"] == [{"level": "country", "code": "FR"}]
    assert source["license_url"] == LICENSE_URL
    assert "Ministère de l'Éducation nationale" in source["authority"]
    assert "data.education.gouv.fr" in source["authority"]
    assert "fr-en-annuaire-education" in source["authority"]
    assert source["attribution"].startswith("Ministère de l'Éducation nationale — Annuaire de l'éducation")
    assert "Licence Ouverte v2.0" in source["attribution"]
    assert "position" in source["attribution"]  # the only transformation is documented
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["release"]["latest"] == {"method": "static-parquet", "url": EXPORT_URL}
    assert source["discovery"]["namespace"] == NAMESPACE
    for legacy_field in ("duckdb", "description", "homepage", "ai", "tags", "topics"):
        assert legacy_field not in source


def test_menj_annuaire_discovery_drops_position_and_reads_the_full_export() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]
    assert discover_sql.count(";") == 1
    assert "?where=" not in discover_sql  # the facade is the whole directory, not one département
    assert "http://" not in discover_sql

    path = _discovered_path()
    assert path.startswith("SELECT * EXCLUDE (position)")
    assert f"read_parquet('{EXPORT_URL}')" in path
    assert path.count("read_parquet(") == 1

    # The native source-SQL validator tokenizes on non-alphanumerics, ignoring string literals;
    # the URL path segment is 'exports', which must never collapse to the blocked token 'export'.
    for sql in (discover_sql, path):
        tokens = set(re.findall(r"[A-Za-z0-9_]+", sql.lower()))
        assert "exports" in tokens
        assert not tokens & BLOCKED_TOKENS


def test_menj_annuaire_columns_hint_matches_the_facade_and_types_the_flags() -> None:
    table = _table()
    assert table["ref"] == REF
    assert table["rows_basis"] == "full"
    assert table["rows_estimate"] == 68549
    assert list(table["columns_hint"]) == COLUMNS
    assert len(COLUMNS) == 70
    assert "position" not in table["columns_hint"]
    assert table["key_columns"] == ["identifiant_de_l_etablissement", "nom_etablissement", "code_departement", "code_commune"]

    hints = table["columns_hint"]
    for column in BIGINT_FLAGS:
        assert hints[column].startswith("BIGINT "), column
    for column in TEXT_FLAGS:
        assert hints[column].startswith("VARCHAR "), column
        assert "'1'" in hints[column], column
    for column in ("code_departement", "code_postal", "code_commune", "code_academie", "code_region", "siren_siret"):
        assert hints[column].startswith("VARCHAR "), column
    assert "'075'" in hints["code_departement"]
    assert "'02A'" in hints["code_departement"]
    for column in ("latitude", "longitude", "coordx_origine", "coordy_origine"):
        assert hints[column].startswith("DOUBLE "), column
    for column in ("date_ouverture", "date_maj_ligne"):
        assert hints[column].startswith("DATE "), column
    assert hints["code_nature"].startswith("BIGINT ")
    assert "REP+" in hints["appartenance_education_prioritaire"]
    # pial and rpi_disperse carry codes, not 0/1 flags.
    assert "UAI" in hints["pial"]
    assert "code" in hints["rpi_disperse"]


def test_menj_annuaire_validation_pairs_a_departement_export_with_the_facade() -> None:
    table = _table()
    [validation] = table["validations"]

    assert validation["id"] == REF
    assert validation["release"] == "latest"
    assert validation["source_release_floats"] is True
    assert validation["compare"] == "exact"
    assert validation["order_by"] == ["identifiant_de_l_etablissement"]
    assert validation["limit"] == 5
    assert "LOAD httpfs;" in validation["direct_sql"]
    assert f"read_parquet('{PARIS_URL}')" in validation["direct_sql"]
    assert "code_departement" not in validation["direct_sql"].split("FROM")[1].split("WHERE")[1]
    assert f"FROM {REF}" in validation["odd_sql"]
    assert "WHERE code_departement = '075'" in validation["odd_sql"]
    assert "read_parquet" not in validation["odd_sql"]
    assert "ATTACH ':memory:' AS odd (TYPE open_data_duck);" in validation["odd_sql"]
    for sql_field in ("direct_sql", "odd_sql"):
        sql = validation[sql_field]
        assert "SELECT identifiant_de_l_etablissement, nom_etablissement, type_etablissement, statut_public_prive, code_commune" in sql
        assert "type_etablissement = 'Lycée' AND statut_public_prive = 'Public'" in sql
        assert "ORDER BY identifiant_de_l_etablissement" in sql
        assert "LIMIT 5" in sql
        assert "position" not in sql


def test_menj_annuaire_warns_about_services_flags_codes_and_the_slow_export() -> None:
    table = _table()
    warnings = "\n".join(table["warnings"])
    assert "type_etablissement IN ('Ecole', 'Collège', 'Lycée')" in warnings
    assert "No pupil or staff counts" in warnings
    assert "BIGINT 0/1" in warnings
    assert "VARCHAR '0'/'1'" in warnings
    assert "'075' not '75'" in warnings
    assert "count(DISTINCT identifiant_de_l_etablissement)" in warnings
    assert "Opendatasoft" in warnings
    assert PARIS_URL in warnings
    assert "exports/csv" in warnings
    assert "pin results by access date" in warnings.lower()
    assert "insee.sirene.unite-legale" in warnings
    assert any(item.startswith("département") for item in table["ask_for"])
    assert any("public, private or both" in item for item in table["ask_for"])
