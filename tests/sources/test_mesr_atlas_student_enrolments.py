from __future__ import annotations

from pathlib import Path

import duckdb

from odd.registry import load_registry
from odd.source_coverage import classify_source, load_plan, source_categories


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "mesr.atlas.student-enrolments"
NAMESPACE = "odd.mesr.latest"
EXPORT = (
    "https://data.enseignementsup-recherche.gouv.fr/api/explore/v2.1/catalog/datasets/"
    "fr-esr-atlas_regional-effectifs-d-etudiants-inscrits/exports/csv?delimiter=%2C&where=niveau_geo%3D%27{level}%27"
)
URLS = {
    "student_enrolments_region": EXPORT.format(level="REGION"),
    "student_enrolments_department": EXPORT.format(level="DEPARTEMENT"),
}
HEADER = (
    "annee_universitaire,niveau_geographique,geo_nom,regroupement,rgp_formations_ou_etablissements,secteur,"
    "secteur_de_l_etablissement,sexe,sexe_de_l_etudiant,effectif,effectifhdccpge,a_des_effectifs_dut,effectif_dut,"
    "a_des_effectifs_ing,effectif_ing,a_des_effectifs_form_ens,effectif_form_ens,a_des_effectifs_apprentis_sts,"
    "effectif_apprentis_en_sts,effectif_atlas,niveau_geo,geo_id,reg_id,aca_id,dep_id,uucr_id,rentree,annee\n"
)
# The BOM is part of the upstream file.
SAMPLES = {
    "student_enrolments_region": "\ufeff" + HEADER + (
        "2025-26,Région,Hauts-de-France,UT,Universités de technologie (UT),PU,Établissements publics,1,Masculin,"
        "2447,2431,non,0,oui,1537,non,0,non,0,2431,REGION,R32,R32,,,,2025,2026\n"
    ),
    # An all-digit académie code must stay text.
    "student_enrolments_department": "\ufeff" + HEADER + (
        "2024-25,Département,Saint-Martin,STS,Sections de techniciens supérieurs (STS) et assimilés,PU,"
        "Établissements publics,2,Feminin,20,20,non,0,non,0,non,0,non,0,20,DEPARTEMENT,D978,R00,978,D978,,2024,2025\n"
    ),
}
EXPECTED = {
    "student_enrolments_region": ("R32", "1", 2447, 2431, 1537),
    "student_enrolments_department": ("D978", "2", 20, 20, 0),
}


def _load_source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def test_mesr_atlas_declares_licence_ouverte_csv_facades() -> None:
    source = _load_source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["categories"] == ["education"]
    assert source["geography"] == [{"level": "country", "code": "FR"}]
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert "ETALAB-Licence-Ouverte-v2.0" in source["license_url"]
    assert "Licence Ouverte 2.0" in source["attribution"]
    assert "Changes: ODD" in source["attribution"]
    assert source["release"]["latest"]["url"] == URLS["student_enrolments_region"]
    assert source["discovery"]["namespace"] == NAMESPACE
    assert [table["id"] for table in source["tables"]] == list(URLS)


def test_mesr_prefix_is_classified_as_developed_national() -> None:
    plan = load_plan(Path("docs/source-coverage.yml"))
    assert classify_source(SOURCE_ID, source_categories(SOURCE_ID), plan.classify) == ("education", "developed-national")


def test_mesr_atlas_tables_have_validation_pairs() -> None:
    for table in _load_source()["tables"]:
        assert table["ref"] == f"{NAMESPACE}.{table['id']}"
        (validation,) = table["validations"]
        assert validation["id"] == table["ref"]
        assert validation["compare"] == "exact"
        assert f"read_csv('{URLS[table['id']]}'" in validation["direct_sql"]
        assert f"FROM {table['ref']}" in validation["odd_sql"]
        # 2025-26 is partly provisional, so the pair uses a closed year.
        for sql in (validation["direct_sql"], validation["odd_sql"]):
            assert "annee_universitaire = '2024-25'" in sql


def test_mesr_atlas_facade_sql_types_and_columns(tmp_path: Path) -> None:
    source = _load_source()
    tables = {table["id"]: table for table in source["tables"]}
    con = duckdb.connect()
    rows = con.execute(source["discovery"]["discover_sql"]).fetchall()
    assert [row[0] for row in rows] == list(URLS)

    for name, reader, sql in rows:
        assert reader == "sql"
        assert URLS[name] in sql
        sample = tmp_path / f"{name}.csv"
        sample.write_text(SAMPLES[name], encoding="utf-8")
        relation = con.sql(sql.replace(URLS[name], str(sample)))
        assert set(relation.columns) == set(tables[name]["columns_hint"])
        picked = relation.select("geo_id, sexe, effectif, effectif_atlas, effectif_ing").fetchall()
        assert picked == [EXPECTED[name]]
        if name == "student_enrolments_department":
            assert relation.select("aca_id").fetchall() == [("978",)]


def test_mesr_atlas_warns_about_double_counting() -> None:
    for table in _load_source()["tables"]:
        warnings = " ".join(table["warnings"])
        assert "Always filter regroupement" in warnings
        assert "effectif_atlas" in warnings
        assert "effectif_ing is 0 on TOTAL rows" in warnings
        assert "provisional" in warnings
