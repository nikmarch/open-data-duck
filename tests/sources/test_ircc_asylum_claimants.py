from __future__ import annotations

import datetime
import re
from pathlib import Path

import duckdb
import pytest

from odd.registry import load_registry
from odd.source_coverage import classify_geography, load_plan

SOURCE_ID = "ircc.asylum-claimants"
NAMESPACE = "odd.ircc_asylum_claimants.latest"
BASE_URL = "https://www.ircc.canada.ca/opendata-donneesouvertes/data/ODP-Asylum-"
PERIOD = {
    "EN_YEAR": "2026", "EN_QUARTER": "Q3", "EN_MONTH": "Sep",
    "FR_ANNEÉ": "2026", "FR_TRIMESTRE": "T3", "FR_MOIS": "sept.",
}  # fmt: skip
PROVINCE = {"EN_PROVINCE_TERRITORY": "Quebec", "FR_PROVINCE_TERRITOIRE": "Québec"}
OFFICE = {"EN_CLAIM_OFFICE_TYPE": "Border", "FR_TYPE_DU_BUREAU_DE_RÉCEPTION_DE_LA_DEMANDE": "Poste frontière"}
COUNTRY = {
    "EN_COUNTRY_RANK": "6", "FR_CLASSEMENT_PAR_PAYS": "6",
    "EN_COUNTRY_OF_CITIZENSHIP": "China, People's Republic of",
    "FR_PAYS_DE_CITOYENNETÉ": "Chine, République populaire de",
}  # fmt: skip
SEPTEMBER = (datetime.date(2026, 9, 1), 2026, "Sep")
# Table id -> file, one upstream row without TOTAL, and the typed row without claimants and suppressed.
TABLES = {
    "by_office_type": (
        "PT_OfficeType",
        {**{k: v for k, v in PERIOD.items() if k not in ("EN_QUARTER", "FR_TRIMESTRE")}, **PROVINCE, **OFFICE},
        (*SEPTEMBER, "Quebec", "Border"),
    ),
    "by_age": (
        "PT_Age",
        {**PERIOD, **PROVINCE, "EN_AGE": "0 to 14 years of age", "FR_ÂGE": "0 à 14 ans"},
        (*SEPTEMBER, "Quebec", "0 to 14 years of age"),
    ),
    "by_gender": (
        "PT_Gender",
        {**PERIOD, **PROVINCE, "EN_GENDER": "Female", "FR_SEXE": "Femmes"},
        (*SEPTEMBER, "Quebec", "Female"),
    ),
    "by_citizenship_office": (
        "Top25CitzOffice-LastYear",
        {**PERIOD, **COUNTRY, **OFFICE},
        (*SEPTEMBER, 6, "China, People's Republic of", "Border"),
    ),
    "by_citizenship_province": (
        "Top25CitzProv-LastYear",
        {**PERIOD, **PROVINCE, **COUNTRY},
        (*SEPTEMBER, "Quebec", 6, "China, People's Republic of"),
    ),
    "claim_vs_current_province": (
        "SecondaryMigration",
        {
            "EN_YEAR": "2026", "FR_ANNEÉ": "2026", "EN_CLAIM_PROVINCE_TERRITORY": "Quebec",
            "FR_PROVINCE_TERRITOIRE_OÙ_LA_DEMANDE_A_ÉTÉ_REÇUE": "Québec",
            "EN_LAST_KNOWN_ADDRESS_PROVINCE_TERRITORY": "Ontario",
            "FR_PROVINCE_TERRITOIRE_DE_LA_DERNIÈRE_ADRESSE_CONNUE": "Ontario",
        },
        (2026, "Quebec", "Ontario"),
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
    row = {**upstream, **changes, "TOTAL": total}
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
    assert source["categories"] == ["conflict-humanitarian", "demographics"]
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
    assert (row["claimants"], row["suppressed"]) == (None, True)


@pytest.mark.parametrize("table_id", ["by_citizenship_office", "by_citizenship_province"])
def test_other_countries_have_no_rank(tmp_path: Path, table_id: str) -> None:
    row = _read(table_id, tmp_path, "40", EN_COUNTRY_RANK="--", EN_COUNTRY_OF_CITIZENSHIP="Other Countries")
    assert (row["country_rank"], row["country"], row["claimants"]) == (None, "Other Countries", 40)


def test_a_new_marker_fails_instead_of_becoming_null(tmp_path: Path) -> None:
    with pytest.raises(duckdb.ConversionException):
        _read("by_office_type", tmp_path, "x")


def test_warnings_cover_pitfalls() -> None:
    for table_id, table in _tables().items():
        warnings = " ".join(table["warnings"])
        assert "hidden value from 0 to 5, not zero" in warnings
        assert "not for calculations" in warnings
        assert "Do not add them together" in warnings
        assert "number of claimants who live in a province" in warnings
        assert ("does not mean zero claims" in warnings) == ("citizenship" in table_id)
