from __future__ import annotations

import datetime
import re
from pathlib import Path

import duckdb
import pytest

from odd.registry import load_registry

SOURCE_ID = "tse.electorate"
NAMESPACE = "odd.tse_electorate.latest"
ZIP_URL = "zip://https://cdn.tse.jus.br/estatistica/sead/odsele/perfil_eleitorado/perfil_eleitorado_{year}.zip"
YEARS = range(1994, 2027, 2)
# Words the native source SQL policy rejects, also inside string literals.
BLOCKED_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
}  # fmt: skip

PLACE = {"SG_UF": "RR", "CD_MUNICIPIO": "03018", "NM_MUNICIPIO": "BOA VISTA", "NR_ZONA": "5"}
PROFILE = {
    "DS_GENERO": "FEMININO",
    "DS_ESTADO_CIVIL": "SOLTEIRO",
    "DS_FAIXA_ETARIA": "25 a 29 anos                  ",
    "DS_GRAU_ESCOLARIDADE": "SUPERIOR COMPLETO",
}
ANSWERS = {
    "DS_RACA_COR": "Parda",
    "DS_IDENTIDADE_GENERO": "Cisgênero",
    "DS_QUILOMBOLA": "NÃO",
    "DS_INTERPRETE_LIBRAS": "SIM",
}
MADE = {"DT_GERACAO": "14/07/2026"}
OLD_COUNTS = {
    "QT_ELEITORES_PERFIL": "12",
    "QT_ELEITORES_BIOMETRIA": "11",
    "QT_ELEITORES_DEFICIENCIA": "2",
    "QT_ELEITORES_INC_NM_SOCIAL": "1",
}
NEW_COUNTS = {
    "QT_ELEITORES": "12",
    "QT_ELEITORES_BIOMETRIA": "11",
    "QT_ELEITORES_DEFICIENCIA": "2",
    "QT_ELEITORES_NOME_SOCIAL": "1",
}


def _source() -> dict:
    registry = load_registry(Path("registry/sources.yml"))
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _table() -> dict:
    [table] = _source()["tables"]
    return table


def _discover(release: str) -> list[tuple]:
    sql = _source()["discovery"]["discover_sql"].replace("{release}", release)
    return duckdb.connect().execute(sql).fetchall()


def _path(release: str) -> str:
    [(name, reader, path)] = _discover(release)
    assert (name, reader) == ("voter_profile", "sql")
    return path


def _upstream(year: int) -> dict[str, str]:
    """One upstream row with the header that TSE uses in that year."""
    if year >= 2022:
        return {**MADE, "AA_ELEICAO": str(year), **PLACE, **PROFILE, **ANSWERS, **NEW_COUNTS}
    answers = {} if year < 2008 or year == 2018 else ANSWERS
    return {**MADE, "ANO_ELEICAO": str(year), **PLACE, **PROFILE, **answers, **OLD_COUNTS}


def _read(year: int, **changes: str) -> list[dict]:
    """Run the facade SQL on one upstream row, as text like read_csv returns it."""
    upstream = {**_upstream(year), **changes}
    connection = duckdb.connect()
    columns = ", ".join(f'"{name}" VARCHAR' for name in upstream)
    marks = ", ".join("?" * len(upstream))
    connection.execute(f"CREATE TABLE file ({columns})")
    connection.execute(f"INSERT INTO file VALUES ({marks})", list(upstream.values()))
    sql, count = re.subn(r"read_csv\(.*all_varchar = true\)", "file", _path(f"x{year}_RR"), flags=re.DOTALL)
    assert count == 1
    result = connection.execute(sql)
    names = [column[0] for column in result.description]
    assert names == list(_table()["columns_hint"])
    return [dict(zip(names, row)) for row in result.fetchall()]


def test_source_metadata() -> None:
    source = _source()
    assert source["status"] == "candidate"
    assert source["categories"] == ["elections", "demographics"]
    assert source["license_url"] == "https://opendefinition.org/licenses/cc-by/"
    for part in ("Tribunal Superior Eleitoral", "CC BY", "Changes:"):
        assert part in source["attribution"]
    assert source["requirements"]["duckdb_extensions"] == ["httpfs", {"name": "zipfs", "repository": "community"}]
    assert source["discovery"]["namespace"] == NAMESPACE
    assert source["release"]["latest"]["resolve_sql"].strip() == "SELECT 'x2026_RR' AS release;"
    assert source["release"]["pinned"] == {"duckdb_setting": "tse_electorate_release", "example": "x2024_SP"}


def test_validation_pair_uses_facade() -> None:
    table = _table()
    [validation] = table["validations"]
    assert table["ref"] == f"{NAMESPACE}.voter_profile"
    assert validation["id"] == "odd.tse_electorate.x2026_RR.voter_profile"
    assert validation["compare"] == "exact"
    assert f"'{ZIP_URL.format(year=2026)}/perfil_eleitorado_2026_RR.csv'" in validation["direct_sql"]
    assert f"FROM {validation['id']}" in validation["odd_sql"]
    assert "read_csv" not in validation["odd_sql"]


@pytest.mark.parametrize("year", YEARS)
def test_discovery_picks_the_file_and_filters_the_state(year: int) -> None:
    path = _path(f"x{year}_rr")
    member = f"perfil_eleitorado_{year}_RR.csv" if year >= 2022 else f"perfil_eleitorado_{year}.csv"
    assert f"'{ZIP_URL.format(year=year)}/{member}'" in path
    # Before 2022 the file is national, so this filter is what makes it one state.
    assert path.endswith("WHERE SG_UF = 'RR'")
    assert "BRASIL" not in path


def test_source_sql_passes_the_native_policy() -> None:
    source = _source()
    for sql in (source["discovery"]["discover_sql"], source["release"]["latest"]["resolve_sql"]):
        assert sql.rstrip().rstrip(";").count(";") == 0
        assert not set(re.findall(r"[a-z0-9_]+", sql.lower())) & BLOCKED_TOKENS
    assert ";" not in _path("x2026_RR")


@pytest.mark.parametrize("release", ["x2025_RR", "x1992_RR", "x2028_RR", "x2026_BR", "x2026_XX", "x2026_RRR", "2026_RR", "latest"])
def test_unknown_release_has_no_table(release: str) -> None:
    assert _discover(release) == []


@pytest.mark.parametrize("state", ["DF", "ZZ"])
def test_federal_district_and_abroad_only_in_years_with_data(state: str) -> None:
    years = [year for year in YEARS if _discover(f"x{year}_{state}")]
    assert years == [1994, 1996, 1998, 2000, 2002, 2004, 2006, 2010, 2014, 2018, 2022, 2026]


@pytest.mark.parametrize("year", YEARS)
def test_every_layout_gives_the_same_typed_columns(year: int) -> None:
    answers = ["Parda", "Cisgênero", "NÃO", "SIM"]
    if year < 2008 or year == 2018:
        answers = [None] * 4
    [row] = _read(year)
    assert list(row.values()) == [
        year, "RR", 3018, "BOA VISTA", 5, "FEMININO", "SOLTEIRO", "25 a 29 anos", "SUPERIOR COMPLETO",
        *answers, 12, 11, 2, 1, datetime.date(2026, 7, 14),
    ]  # fmt: skip


def test_not_recorded_markers_become_null() -> None:
    [row] = _read(1994, NR_ZONA="-1", DS_ESTADO_CIVIL="#NE", DS_FAIXA_ETARIA="#NE", DS_GRAU_ESCOLARIDADE="#NULO")
    assert [row[name] for name in ("zone", "marital_status", "age_group", "education")] == [None] * 4
    [row] = _read(2012, **dict.fromkeys(ANSWERS, "#NE"))
    assert [row[name] for name in ("race", "gender_identity", "quilombola", "sign_language_interpreter")] == [None] * 4


def test_not_stated_stays_a_label() -> None:
    [row] = _read(2026, DS_RACA_COR="NÃO INFORMADO", DS_GENERO="NÃO INFORMADO")
    assert (row["race"], row["gender"]) == ("NÃO INFORMADO", "NÃO INFORMADO")


def test_other_states_are_left_out() -> None:
    assert _read(2020, SG_UF="SP") == []


def test_bad_count_fails_instead_of_becoming_null() -> None:
    with pytest.raises(duckdb.ConversionException):
        _read(2026, QT_ELEITORES="n/a")


def test_warnings_cover_pitfalls() -> None:
    warnings = " ".join(_table()["warnings"])
    for part in (
        "SET VARIABLE tse_electorate_release = 'x2024_SP'",
        "Always use sum(voters)",
        "Do not use DISTINCT",
        "not people who voted",
        "Race and gender identity are missing for most voters",
        "Not every year has every column",
        "the file has no data",
        "TSE to IBGE",
    ):
        assert part in warnings
