from __future__ import annotations

import datetime
import re
from decimal import Decimal
from pathlib import Path

import duckdb
import pytest

from odd.registry import load_registry

SOURCE_ID = "tse.polls"
NAMESPACE = "odd.tse_polls.latest"
BASE_URL = "zip://https://cdn.tse.jus.br/estatistica/sead/odsele/pesquisa_eleitoral"
YEARS = range(2012, 2027, 2)
# These years have other column names, other dates and no national polls file.
OTHER_LAYOUT = (2016, 2018)
# Words the native source SQL policy rejects, also inside string literals.
BLOCKED_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
}  # fmt: skip


def _source() -> dict:
    registry = load_registry(Path("registry/sources.yml"))
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _table(name: str) -> dict:
    return next(table for table in _source()["tables"] if table["id"] == name)


def _discover(release: str) -> list[tuple]:
    sql = _source()["discovery"]["discover_sql"].replace("{release}", release)
    return duckdb.connect().execute(sql).fetchall()


def _paths(release: str) -> dict[str, str]:
    rows = _discover(release)
    assert [(name, reader) for name, reader, _ in rows] == [("polls", "sql"), ("sponsors", "sql")]
    return {name: path for name, _, path in rows}


def _poll(year: int) -> dict[str, str]:
    """One upstream poll with the header that TSE uses in that year."""
    other = year in OTHER_LAYOUT
    row = {
        "DT_GERACAO": "30/12/2026",
        "AA_ELEICAO": str(year),
        "NM_ELEICAO": "Eleições",
        "SG_UF": "SP",
        "SG_UE": "01392",
        "NM_UE": "RIO BRANCO",
        "NR_PROTOCOLO_REGISTRO": f"SP00001{year}",
        "DT_REGISTRO": "03/05/2018" if other else "2022-05-03 16:06:53",
        "NR_CNPJ_EMPRESA": "04816658000127",
        "NM_EMPRESA": "INSTITUTO A LTDA. ",
        "NM_EMPRESA_FANTASIA": "#NULO#",
        "DT_INICIO_PESQUISA": "04/05/2018" if other else "2022-05-04 00:00:00",
        "DT_FIM_PESQUISA": "08/05/2018" if other else "2022-05-08 00:00:00",
        "VR_PESQUISA": "49360,18",
        "DS_METODOLOGIA_PESQUISA": "Pesquisa quantitativa",
    }
    if other:
        return {**row, "DS_CARGOS": "Prefeito", "QT_ENTREVISTADOS": "600", "NM_CONTRATANTE": "CLIENTE A"}
    row |= {"DS_CARGO": "Prefeito", "QT_ENTREVISTADO": "600", "ST_PESQUISA_PROPRIA": "S"}
    return {**row, "DT_DIVULGACAO": "2022-05-09 00:00:00"} if year >= 2022 else row


def _sponsor(year: int) -> dict[str, str]:
    return {
        "DT_GERACAO": "30/12/2026",
        "AA_ELEICAO": str(year),
        "NR_PROTOCOLO_REGISTRO": f"SP00001{year}",
        "NR_CPF_CNPJ_CONTRATANTE": "04816658000127",
        "NM_CONTRATANTE": "JORNAL B",
        "VR_PAGO_CONTRATANTE": "1000,50",
        "ST_CONTRATANTE_PAGANTE": "S",
        "DS_ORIGEM_RECURSO": "Recursos Próprios",
    }


def _read(table: str, year: int, *changes: dict[str, str]) -> list[dict]:
    """Run the facade SQL on upstream rows, as text like read_csv returns them."""
    base = _poll(year) if table == "polls" else _sponsor(year)
    connection = duckdb.connect()
    columns = ", ".join(f'"{name}" VARCHAR' for name in base)
    connection.execute(f"CREATE TABLE file ({columns})")
    for change in changes or ({},):
        assert set(change) <= set(base)
        connection.execute(f"INSERT INTO file VALUES ({', '.join('?' * len(base))})", list({**base, **change}.values()))
    sql, count = re.subn(r"read_csv\(.*all_varchar = true\)", "file", _paths(f"x{year}")[table], flags=re.DOTALL)
    assert count == 1
    result = connection.execute(sql)
    names = [column[0] for column in result.description]
    assert names == list(_table(table)["columns_hint"])
    return [dict(zip(names, row)) for row in result.fetchall()]


def test_source_metadata() -> None:
    source = _source()
    assert source["status"] == "candidate"
    assert source["categories"] == ["elections"]
    assert source["license_url"] == "https://opendefinition.org/licenses/cc-by/"
    for part in ("Tribunal Superior Eleitoral", "CC BY", "Changes:", "leaves out personal tax numbers"):
        assert part in source["attribution"]
    assert source["discovery"]["namespace"] == NAMESPACE
    assert source["release"]["latest"]["resolve_sql"].strip() == "SELECT 'x2026' AS release;"
    assert source["release"]["pinned"] == {"duckdb_setting": "tse_polls_release", "example": "x2024"}


@pytest.mark.parametrize(("name", "file"), [("polls", "pesquisa_eleitoral"), ("sponsors", "pesquisa_contratante")])
def test_validation_pair_uses_facade(name: str, file: str) -> None:
    table = _table(name)
    [validation] = table["validations"]
    assert table["ref"] == f"{NAMESPACE}.{name}"
    assert validation["id"] == f"odd.tse_polls.x2026.{name}"
    assert validation["compare"] == "exact"
    assert f"'{BASE_URL}/{file}_2026.zip/{file}_2026_BRASIL.csv'" in validation["direct_sql"]
    assert f"FROM {validation['id']}" in validation["odd_sql"]
    assert "read_csv" not in validation["odd_sql"]


@pytest.mark.parametrize("year", YEARS)
def test_discovery_reads_each_poll_file_once(year: int) -> None:
    paths = _paths(f"x{year}")
    # BRASIL repeats the state files, so reading everything is right only without it.
    member = "*" if year in OTHER_LAYOUT else "BRASIL"
    assert f"'{BASE_URL}/pesquisa_eleitoral_{year}.zip/pesquisa_eleitoral_{year}_{member}.csv'" in paths["polls"]
    assert f"'{BASE_URL}/pesquisa_contratante_{year}.zip/pesquisa_contratante_{year}_BRASIL.csv'" in paths["sponsors"]


def test_source_sql_passes_the_native_policy() -> None:
    source = _source()
    for sql in (source["discovery"]["discover_sql"], source["release"]["latest"]["resolve_sql"]):
        assert sql.rstrip().rstrip(";").count(";") == 0
        assert not set(re.findall(r"[a-z0-9_]+", sql.lower())) & BLOCKED_TOKENS
    assert not any(";" in path for path in _paths("x2026").values())


@pytest.mark.parametrize("release", ["x2010", "x2025", "x2028", "x2026_SP", "2026", "latest"])
def test_unknown_release_has_no_table(release: str) -> None:
    assert _discover(release) == []


@pytest.mark.parametrize("year", YEARS)
def test_every_layout_gives_the_same_typed_columns(year: int) -> None:
    other = year in OTHER_LAYOUT
    day = datetime.date(2018 if other else 2022, 5, 4)
    [row] = _read("polls", year)
    assert list(row.values()) == [
        year, "Eleições", "SP", "01392", "RIO BRANCO", f"SP00001{year}",
        datetime.datetime(2018, 5, 3) if other else datetime.datetime(2022, 5, 3, 16, 6, 53),
        None if other else True, "04816658000127", "INSTITUTO A LTDA.", None, "Prefeito",
        day, day.replace(day=8), datetime.date(2022, 5, 9) if year >= 2022 else None,
        600, Decimal("49360.18"), "Pesquisa quantitativa", datetime.date(2026, 12, 30),
    ]  # fmt: skip
    [row] = _read("sponsors", year)
    assert list(row.values()) == [
        year, f"SP00001{year}", "JORNAL B", "04816658000127", False, True,
        Decimal("1000.50"), "Recursos Próprios", datetime.date(2026, 12, 30),
    ]  # fmt: skip


def test_empty_markers_become_null() -> None:
    [row] = _read("polls", 2012, {"ST_PESQUISA_PROPRIA": "#NE", "NM_EMPRESA_FANTASIA": "#NE", "DS_CARGO": "#NULO#"})
    assert (row["is_own_poll"], row["pollster_trade_name"], row["offices"]) == (None, None, None)
    for marker in ("-1", "-3"):
        change = {"NR_CPF_CNPJ_CONTRATANTE": "-1", "VR_PAGO_CONTRATANTE": marker, "DS_ORIGEM_RECURSO": "#NULO#"}
        [row] = _read("sponsors", 2012, change)
        assert [row[name] for name in ("sponsor_cnpj", "is_person", "amount_paid_brl", "money_origin")] == [None] * 4


def test_personal_tax_number_is_never_returned() -> None:
    [row] = _read("sponsors", 2026, {"NR_CPF_CNPJ_CONTRATANTE": "12345678901", "NM_CONTRATANTE": "ANA SILVA 12345678901"})
    assert (row["sponsor_cnpj"], row["is_person"], row["sponsor"]) == (None, True, "ANA SILVA [CPF]")


@pytest.mark.parametrize("number", ["12345678901", "123.456.789-01", "123.456.789 - 01", "123. 456.789 - 01", "123 456 789 01"])
def test_personal_tax_number_in_text_is_masked(number: str) -> None:
    [row] = _read("polls", 2026, {"NM_EMPRESA": f"ANA {number}", "DS_METODOLOGIA_PESQUISA": f"CPF:{number}, casa a casa"})
    assert (row["pollster"], row["methodology"]) == ("ANA [CPF]", "CPF:[CPF], casa a casa")


@pytest.mark.parametrize(("text", "masked"), [("CPF 123.456.789-01RG 123", "CPF [CPF]RG 123"), ("12345678901ANA", "[CPF]ANA"), ("12345678901_X", "[CPF]_X")])
def test_personal_tax_number_followed_by_letter_is_masked(text: str, masked: str) -> None:
    [row] = _read("polls", 2026, {"NM_EMPRESA": text, "DS_METODOLOGIA_PESQUISA": text})
    assert (row["pollster"], row["methodology"]) == (masked, masked)


def test_company_tax_number_in_text_is_kept() -> None:
    for number in ("04816658000127", "04.816.658/0001-27"):
        [row] = _read("sponsors", 2012, {"NM_CONTRATANTE": f"JORNAL B {number}"})
        assert row["sponsor"] == f"JORNAL B {number}"


@pytest.mark.parametrize("year", OTHER_LAYOUT)
def test_poll_repeated_for_each_sponsor_is_one_row(year: int) -> None:
    assert len(_read("polls", year, {}, {"NM_CONTRATANTE": "CLIENTE B"})) == 1
    # One registration number can belong to two polls. Both stay.
    assert len(_read("polls", year, {}, {"NM_EMPRESA": "INSTITUTO B"})) == 2


def test_bad_number_fails_instead_of_becoming_null() -> None:
    with pytest.raises(duckdb.ConversionException):
        _read("polls", 2026, {"QT_ENTREVISTADO": "n/a"})


def test_warnings_cover_pitfalls() -> None:
    polls = " ".join(_table("polls")["warnings"])
    for part in ("tse_polls_release = 'x2024'", "does not have the results", "R$5,000,000", "two different polls"):
        assert part in polls
    sponsors = " ".join(_table("sponsors")["warnings"])
    for part in ("do not sum cost_brl", "often the pollster itself", "Use is_payer", "private people"):
        assert part in sponsors
