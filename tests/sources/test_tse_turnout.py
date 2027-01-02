from __future__ import annotations

import datetime
import re
from pathlib import Path

import duckdb
import pytest

from odd.registry import load_registry

SOURCE_ID = "tse.turnout"
NAMESPACE = "odd.tse_turnout.latest"
ZIP_URL = "zip://https://cdn.tse.jus.br/estatistica/sead/odsele/perfil_comparecimento_abstencao/perfil_comparecimento_abstencao_{year}.zip"
YEARS = [2012, 2014, 2016, 2018, 2020]
STATES = [
    "AC", "AL", "AM", "AP", "BA", "CE", "ES", "GO", "MA", "MG", "MS", "MT", "PA",
    "PB", "PE", "PI", "PR", "RJ", "RN", "RO", "RR", "RS", "SC", "SE", "SP", "TO",
]  # fmt: skip
# Words the native source SQL policy rejects, also inside string literals.
BLOCKED_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
}  # fmt: skip

# One upstream row as TSE writes it: every column is text, codes next to labels.
UPSTREAM = {
    "DT_GERACAO": "30/04/2025",
    "HH_GERACAO": "02:43:44",
    "ANO_ELEICAO": "2020",
    "NR_TURNO": "1",
    "SG_UF": "AC",
    "CD_MUNICIPIO": "01392",
    "NM_MUNICIPIO": "RIO BRANCO",
    "NR_ZONA": "1",
    "CD_GENERO": "4",
    "DS_GENERO": "FEMININO",
    "CD_ESTADO_CIVIL": "1",
    "DS_ESTADO_CIVIL": "SOLTEIRO",
    "CD_FAIXA_ETARIA": "2529",
    "DS_FAIXA_ETARIA": "25 a 29 anos                  ",
    "CD_GRAU_ESCOLARIDADE": "8",
    "DS_GRAU_ESCOLARIDADE": "SUPERIOR COMPLETO",
    "CD_COR_RACA": "-1",
    "DS_COR_RACA": "NÃO INFORMADO",
    "CD_QUILOMBOLA": "-1",
    "DS_QUILOMBOLA": "NÃO INFORMADO",
    "CD_INTERPRETE_LIBRAS": "-1",
    "DS_INTERPRETE_LIBRAS": "NÃO INFORMADO",
    "CD_IDENTIDADE_GENERO": "-1",
    "DS_IDENTIDADE_GENERO": "NÃO INFORMADO",
    "CD_IDIOMA_INDIGENA": "-1",
    "DS_IDIOMA_INDIGENA": "NÃO INFORMADO",
    "CD_GRUPO_INDIGENA": "-1",
    "DS_GRUPO_INDIGENA": "NÃO INFORMADO",
    "QT_APTOS": "100",
    "QT_COMPARECIMENTO": "80",
    "QT_ABSTENCAO": "20",
    "QT_COMPARECIMENTO_DEFICIENCIA": "6",
    "QT_ABSTENCAO_DEFICIENCIA": "2",
    "QT_COMPARECIMENTO_TTE": "3",
    "QT_ABSTENCAO_TTE": "1",
    "QT_COMPAREC_FACULTATIVO": "10",
    "QT_ABST_FACULTATIVO": "5",
    "QT_COMPAREC_OBRIGATORIO": "70",
    "QT_ABST_OBRIGATORIO": "15",
    "QT_COMPAREC_DEFIC_FACULTATIVO": "1",
    "QT_ABST_DEFIC_FACULTATIVO": "0",
    "QT_COMPAREC_DEFIC_OBRIGATORIO": "5",
    "QT_ABST_DEFIC_OBRIGATORIO": "2",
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
    assert (name, reader) == ("turnout_profile", "sql")
    return path


def _read(release: str = "x2020_AC", **changes: str) -> list[dict]:
    """Run the facade SQL on one upstream row, as text like read_csv returns it."""
    upstream = {**UPSTREAM, **changes}
    connection = duckdb.connect()
    columns = ", ".join(f'"{name}" VARCHAR' for name in upstream)
    marks = ", ".join("?" * len(upstream))
    connection.execute(f"CREATE TABLE file ({columns})")
    connection.execute(f"INSERT INTO file VALUES ({marks})", list(upstream.values()))
    sql, count = re.subn(r"read_csv\(.*all_varchar = true\)", "file", _path(release), flags=re.DOTALL)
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
    for part in ("Tribunal Superior Eleitoral", "Comparecimento e Abstenção", "CC BY", "Changes:"):
        assert part in source["attribution"]
    assert source["requirements"]["duckdb_extensions"] == ["httpfs", {"name": "zipfs", "repository": "community"}]
    assert source["discovery"]["namespace"] == NAMESPACE
    assert source["release"]["latest"]["resolve_sql"].strip() == "SELECT 'x2020_AC' AS release;"
    assert source["release"]["latest"]["source_release"] == "2020_AC"
    assert source["release"]["pinned"] == {"duckdb_setting": "tse_turnout_release", "example": "x2018_SP"}


def test_validation_pair_uses_facade() -> None:
    table = _table()
    [validation] = table["validations"]
    assert table["ref"] == f"{NAMESPACE}.turnout_profile"
    assert validation["id"] == "odd.tse_turnout.x2020_AC.turnout_profile"
    assert (validation["release"], validation["source_release"]) == ("x2020_AC", "2020_AC")
    assert validation["compare"] == "exact"
    assert f"'{ZIP_URL.format(year=2020)}/perfil_comparecimento_abstencao_2020_AC.csv'" in validation["direct_sql"]
    assert "WHERE NR_TURNO = '1'" in validation["direct_sql"]
    assert f"FROM {validation['id']}" in validation["odd_sql"]
    assert "WHERE round = 1" in validation["odd_sql"]
    assert "read_csv" not in validation["odd_sql"]


@pytest.mark.parametrize("year", YEARS)
def test_discovery_picks_the_state_file(year: int) -> None:
    path = _path(f"x{year}_ac")
    assert f"'{ZIP_URL.format(year=year)}/perfil_comparecimento_abstencao_{year}_AC.csv'" in path
    assert path.endswith("WHERE SG_UF = 'AC'")
    assert "BRASIL" not in path


def test_source_sql_passes_the_native_policy() -> None:
    source = _source()
    for sql in (source["discovery"]["discover_sql"], source["release"]["latest"]["resolve_sql"]):
        assert sql.rstrip().rstrip(";").count(";") == 0
        assert not set(re.findall(r"[a-z0-9_]+", sql.lower())) & BLOCKED_TOKENS
    assert ";" not in _path("x2020_AC")


@pytest.mark.parametrize(
    "release",
    ["x2010_AC", "x2022_AC", "x2024_SP", "x2019_AC", "x2020_BR", "x2020_XX", "x2020_ACC", "2020_AC", "latest"],
)
def test_unknown_release_has_no_table(release: str) -> None:
    assert _discover(release) == []


@pytest.mark.parametrize("year", YEARS)
def test_every_state_has_a_table_in_every_year(year: int) -> None:
    assert all(_discover(f"x{year}_{state}") for state in STATES)


@pytest.mark.parametrize("state", ["DF", "ZZ"])
def test_federal_district_and_abroad_only_in_general_elections(state: str) -> None:
    years = [year for year in YEARS if _discover(f"x{year}_{state}")]
    assert years == [2014, 2018]
    # 2014 has their own files; 2018 only has them inside the national file.
    assert f"perfil_comparecimento_abstencao_2014_{state}.csv" in _path(f"x2014_{state}")
    path = _path(f"x2018_{state}")
    assert "perfil_comparecimento_abstencao_2018_BRASIL.csv" in path
    assert path.endswith(f"WHERE SG_UF = '{state}'")


def test_upstream_row_becomes_typed_columns() -> None:
    [row] = _read()
    assert list(row.values()) == [
        2020, 1, "AC", 1392, "RIO BRANCO", 1, "FEMININO", "SOLTEIRO", "25 a 29 anos", "SUPERIOR COMPLETO",
        100, 80, 20, 70, 15, 10, 5, 6, 2, 5, 2, 1, 0, 3, 1, datetime.date(2025, 4, 30),
    ]  # fmt: skip


def test_counts_add_up_by_construction() -> None:
    [row] = _read()
    assert row["eligible"] == row["voted"] + row["abstained"]
    assert row["voted"] == row["voted_compulsory"] + row["voted_optional"]
    assert row["abstained"] == row["abstained_compulsory"] + row["abstained_optional"]
    assert row["voted_with_disability"] == row["voted_with_disability_compulsory"] + row["voted_with_disability_optional"]


def test_second_round_and_invalid_age_stay_as_they_are() -> None:
    [row] = _read(NR_TURNO="2", DS_FAIXA_ETARIA="Inválido", CD_FAIXA_ETARIA="-3")
    assert (row["round"], row["age_group"]) == (2, "Inválido")


def test_not_stated_stays_a_label() -> None:
    [row] = _read(DS_GENERO="NÃO INFORMADO", DS_GRAU_ESCOLARIDADE="NÃO INFORMADO")
    assert (row["gender"], row["education"]) == ("NÃO INFORMADO", "NÃO INFORMADO")


def test_unused_profile_columns_are_left_out() -> None:
    names = set(_table()["columns_hint"])
    assert not names & {"race", "quilombola", "sign_language_interpreter", "gender_identity"}
    assert "DS_COR_RACA" not in _path("x2020_AC")


def test_other_states_are_left_out() -> None:
    assert _read(SG_UF="SP") == []
    assert _read("x2018_DF", SG_UF="AC") == []


def test_bad_count_fails_instead_of_becoming_null() -> None:
    with pytest.raises(duckdb.ConversionException):
        _read(QT_APTOS="n/a")


def test_warnings_cover_pitfalls() -> None:
    warnings = " ".join(_table()["warnings"])
    for part in (
        "SET VARIABLE tse_turnout_release = 'x2018_SP'",
        "Always filter on round",
        "counts people twice",
        "count(*) counts groups",
        "no Federal District (DF) and no voters abroad (ZZ)",
        "2022, 2024 and 2026",
        "'NÃO INFORMADO' in 2012 to 2020",
        "not votes for candidates",
        "compulsory",
        "'Inválido'",
        "TSE to IBGE",
        "national file",
    ):
        assert part in warnings
    assert _table()["ask_for"][:3] == ["election year", "state", "round"]
