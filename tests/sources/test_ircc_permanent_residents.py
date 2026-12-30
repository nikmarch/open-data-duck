from __future__ import annotations

import datetime
import re
from pathlib import Path

import duckdb
import pytest

from odd.registry import load_registry
from odd.source_coverage import classify_geography, load_plan

SOURCE_ID = "ircc.permanent-residents"
NAMESPACE = "odd.ircc_permanent_residents.latest"
BASE_URL = "https://www.ircc.canada.ca/opendata-donneesouvertes/data/ODP-PR-"
PERIOD = {
    "EN_YEAR": "2026", "EN_QUARTER": "Q3", "EN_MONTH": "Sep",
    "FR_ANNÉE": "2026", "FR_TRIMESTRE": "T3", "FR_MOIS": "sept.",
}  # fmt: skip
PROVINCE = {"EN_PROVINCE_TERRITORY": "Quebec", "FR_PROVINCE_TERRITOIRE": "Québec"}
COUNTRY = {
    "EN_COUNTRY_OF_CITIZENSHIP": "China, People's Republic of",
    "FR_PAYS_DE_CITOYENNETÉ": "Chine, République populaire de",
}
COMPONENT = "EN_IMMIGRATION_CATEGORY-COMPONENT"
START_UP = {
    "EN_IMMIGRATION_CATEGORY-MAIN_CATEGORY": "Economic",
    "FR_CATÉGORIE_D'IMMIGRATION-CATÉGORIE_PRINCIPALE": "Économique",
    "EN_IMMIGRATION_CATEGORY-GROUP": "Business",
    "FR_CATÉGORIE_D'IMMIGRATION-GROUPE": "Programme des gens d’affaires",
    COMPONENT: "Start-up Business",
    "FR_CATÉGORIE_D'IMMIGRATION-COMPOSANTE": "Démarrage d'entreprise",
}
SEPTEMBER = (datetime.date(2026, 9, 1), 2026, "Sep")
# Table id -> file, one upstream row without the total, and the typed row without the count and suppressed.
TABLES = {
    "by_citizenship": ("Citz", {**PERIOD, **COUNTRY}, (*SEPTEMBER, "China, People's Republic of")),
    "by_citizenship_category": (
        "Citz_immcat",
        {**PERIOD, **COUNTRY, **START_UP, COMPONENT: "Démarrage d'entreprise"},
        (*SEPTEMBER, "China, People's Republic of", "Economic", "Business", "Start-up Business"),
    ),
    "by_province_category": (
        "PT_IMMCAT",
        {**PERIOD, **PROVINCE, **START_UP},
        (*SEPTEMBER, "Quebec", "Economic", "Business", "Start-up Business"),
    ),
    "by_metro_area": (
        "PT_CMA",
        {
            **PERIOD, "EN_CENSUS_METROPOLITAN_AREA": "Montréal",
            "FR_RÉGION_MÉTROPOLITAINE_DE_RECENSEMENT": "Montréal", **PROVINCE,
        },
        (*SEPTEMBER, "Quebec", "Montréal"),
    ),
    "by_census_subdivision": (
        "CSD",
        {
            **PERIOD, "EN_PROVINCE_TERRITORY": "Alberta", "FR_PROVINCE_TERRITOIRE": "Alberta",
            "EN_CENSUS_DIVISION": "Division No.  6", "FR_DIVISION_DE_RECENSEMENT": "Division No.  6",
            "EN_CENSUS_SUBDIVISION": "Calgary", "FR_SUBDIVISION_DE_RECENSEMENT": "Calgary",
        },
        (*SEPTEMBER, "Alberta", "Division No. 6", "Calgary"),
    ),
    "by_occupation": (
        "PT_NOC4",
        {
            **PERIOD, "EN_PROVINCE/TERRITORY": "Quebec", "FR_PROVINCE/TERRITOIRE": "Québec",
            "EN_OCCUPATION": "0013 - Senior managers - financial, communications and other business services",
            "FR_PROFESSION": "0013 - Cadres supérieurs/cadres supérieures",
        },
        (*SEPTEMBER, "Quebec", "0013", "Senior managers - financial, communications and other business services"),
    ),
    "by_age": (
        "AgeGroup",
        {**PERIOD, **PROVINCE, "EN_AGE": "0 to 14 years old", "FR_ÂGE": "0 à 14 ans"},
        (*SEPTEMBER, "Quebec", "0 to 14 years old"),
    ),
    "by_gender": (
        "Gender",
        {**PERIOD, **PROVINCE, "EN_GENDER": "Female", "FR_SEXE": "Femmes"},
        (*SEPTEMBER, "Quebec", "Female"),
    ),
}  # fmt: skip
# Words the native source SQL policy rejects, also inside string literals.
BLOCKED_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
}  # fmt: skip


def _source() -> dict:
    registry = load_registry(Path("registry/sources.yml"))
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _tables() -> dict[str, dict]:
    return {table["id"]: table for table in _source()["tables"]}


def _paths() -> dict[str, str]:
    rows = duckdb.connect().execute(_source()["discovery"]["discover_sql"]).fetchall()
    assert all(reader == "sql" for _, reader, _ in rows)
    return {name: path for name, _, path in rows}


def _read(table_id: str, tmp_path: Path, total: str, **changes: str) -> dict:
    """Run the facade SQL on a one-row copy of the upstream file."""
    file, upstream, _ = TABLES[table_id]
    # The census subdivision file is the only one with a mixed-case header.
    row = {**upstream, **changes, "Total" if file == "CSD" else "TOTAL": total}
    fixture = tmp_path / "upstream.csv"
    fixture.write_bytes(("\t".join(row) + "\r\n" + "\t".join(row.values()) + "\r\n").encode())
    sql = _paths()[table_id]
    url = f"{BASE_URL}{file}.csv"
    assert sql.count(url) == 1
    result = duckdb.connect().execute(sql.replace(url, str(fixture)))
    names = [column[0] for column in result.description]
    assert names == list(_tables()[table_id]["columns_hint"])
    [values] = result.fetchall()
    return dict(zip(names, values))


def test_source_metadata() -> None:
    source = _source()
    assert source["status"] == "candidate"
    assert source["categories"] == ["demographics"]
    assert source["geography"] == [{"level": "country", "code": "CA"}]
    assert source["license_url"] == "https://open.canada.ca/en/open-government-licence-canada"
    assert "Contains information licensed under the Open Government Licence – Canada" in source["attribution"]
    assert source["discovery"]["namespace"] == NAMESPACE
    assert list(_tables()) == list(TABLES)
    assert classify_geography(SOURCE_ID, load_plan().classify) == "developed-national"


def test_validation_pairs_use_facades() -> None:
    for table_id, table in _tables().items():
        [validation] = table["validations"]
        assert table["ref"] == validation["id"] == f"{NAMESPACE}.{table_id}"
        assert validation["compare"] == "exact"
        assert f"{BASE_URL}{TABLES[table_id][0]}.csv" in validation["direct_sql"]
        assert f"FROM {table['ref']}" in validation["odd_sql"]
        assert "read_csv" not in validation["odd_sql"]


def test_discovery_sql_passes_the_native_policy() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]
    assert discover_sql.count(";") == 1
    paths = _paths()
    assert set(paths) == set(TABLES)
    for sql in (discover_sql, *paths.values()):
        assert not set(re.findall(r"[a-z0-9_]+", sql.lower())) & BLOCKED_TOKENS


@pytest.mark.parametrize("table_id", TABLES)
def test_row_is_typed(tmp_path: Path, table_id: str) -> None:
    row = _read(table_id, tmp_path, "1,235")
    assert tuple(row.values()) == (*TABLES[table_id][2], 1235, False)


@pytest.mark.parametrize("table_id", TABLES)
def test_hidden_value_is_null_and_flagged(tmp_path: Path, table_id: str) -> None:
    row = _read(table_id, tmp_path, "--")
    assert (row["permanent_residents"], row["suppressed"]) == (None, True)


@pytest.mark.parametrize(
    ("upstream", "category"),
    [
        ("Époux ou conjoints de fait parrainés", "Sponsored Spouse or Partner"),
        ("Catégorie de l’expérience canadienne", "Canadian Experience"),
        ("Skilled Worker", "Skilled Worker"),
        ("Nouveau programme", "Nouveau programme"),
    ],
)
def test_french_category_is_translated_and_others_are_kept(tmp_path: Path, upstream: str, category: str) -> None:
    row = _read("by_citizenship_category", tmp_path, "40", **{COMPONENT: upstream})
    assert row["category"] == category


def test_other_occupations_have_no_code(tmp_path: Path) -> None:
    row = _read("by_occupation", tmp_path, "40", EN_OCCUPATION="Other occupations")
    assert (row["noc_code"], row["occupation"]) == (None, "Other occupations")


def test_a_new_marker_fails_instead_of_becoming_null(tmp_path: Path) -> None:
    with pytest.raises(duckdb.ConversionException):
        _read("by_gender", tmp_path, "x")


def test_warnings_cover_pitfalls() -> None:
    for table_id, table in _tables().items():
        warnings = " ".join(table["warnings"])
        assert "hidden value from 0 to 5, not zero" in warnings
        assert "not for calculations" in warnings
        assert "Do not add them together" in warnings
        assert ("not where they live now" in warnings) == ("citizenship" not in table_id)
        assert ("aged 15 or older" in warnings) == (table_id == "by_occupation")
