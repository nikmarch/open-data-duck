from __future__ import annotations

import datetime
import re
from decimal import Decimal
from pathlib import Path

import duckdb
import pytest

from odd.registry import load_registry

SOURCE_ID = "tse.candidate-assets"
NAMESPACE = "odd.tse_candidate_assets.latest"
ZIP_URL = "zip://https://cdn.tse.jus.br/estatistica/sead/odsele/bem_candidato/bem_candidato_{year}.zip"
YEARS = range(2006, 2027, 2)
OLD_ITEM_NUMBER_YEARS = {2006, 2008, 2010, 2012, 2016}
# Words the native source SQL policy rejects, also inside string literals.
BLOCKED_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
}  # fmt: skip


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
    assert (name, reader) == ("declared_assets", "sql")
    return path


def _upstream(year: int) -> dict[str, str]:
    """One upstream row with the header that TSE uses in that year."""
    old = year in OLD_ITEM_NUMBER_YEARS
    return {
        "DT_GERACAO": "30/12/2026",
        "HH_GERACAO": "19:30:45",
        "ANO_ELEICAO": str(year),
        "CD_TIPO_ELEICAO": "2",
        "NM_TIPO_ELEICAO": "Eleição Ordinária",
        "CD_ELEICAO": "619",
        "DS_ELEICAO": " Eleições Municipais",
        "DT_ELEICAO": "06/10/2024",
        "SG_UF": "AC",
        "SG_UE": "01392",
        "NM_UE": "RIO BRANCO",
        "SQ_CANDIDATO": "10002532416",
        "NR_ORDEM_CANDIDATO" if old else "NR_ORDEM_BEM_CANDIDATO": "3",
        "CD_TIPO_BEM_CANDIDATO": "12",
        "DS_TIPO_BEM_CANDIDATO": "Casa",
        "DS_BEM_CANDIDATO": " CASA\n",
        "VR_BEM_CANDIDATO": "297185,71",
        "DT_ULTIMA_ATUALIZACAO" if old else "DT_ULT_ATUAL_BEM_CANDIDATO": "#NE",
        "HH_ULTIMA_ATUALIZACAO" if old else "HH_ULT_ATUAL_BEM_CANDIDATO": "#NE",
    }


def _read(year: int, **changes: str) -> dict:
    """Run the facade SQL on one upstream row, as text like read_csv returns it."""
    upstream = {**_upstream(year), **changes}
    connection = duckdb.connect()
    columns = ", ".join(f'"{name}" VARCHAR' for name in upstream)
    marks = ", ".join("?" * len(upstream))
    connection.execute(f"CREATE TABLE file ({columns})")
    connection.execute(f"INSERT INTO file VALUES ({marks})", list(upstream.values()))
    sql, count = re.subn(r"read_csv\(.*all_varchar = true\)", "file", _path(f"x{year}_AC"), flags=re.DOTALL)
    assert count == 1
    result = connection.execute(sql)
    names = [column[0] for column in result.description]
    assert names == list(_table()["columns_hint"])
    [row] = result.fetchall()
    return dict(zip(names, row))


def test_source_metadata() -> None:
    source = _source()
    assert source["status"] == "candidate"
    assert source["categories"] == ["elections"]
    assert source["license_url"] == "https://opendefinition.org/licenses/cc-by/"
    for part in ("Tribunal Superior Eleitoral", "CC BY", "Changes:"):
        assert part in source["attribution"]
    assert source["requirements"]["duckdb_extensions"] == [
        "httpfs",
        "encodings",
        {"name": "zipfs", "repository": "community"},
    ]
    assert source["discovery"]["namespace"] == NAMESPACE
    assert source["release"]["latest"]["resolve_sql"].strip() == "SELECT 'x2026_AC' AS release;"
    assert source["release"]["pinned"] == {"duckdb_setting": "tse_candidate_assets_release", "example": "x2024_SP"}


def test_validation_pair_uses_facade_and_no_personal_text() -> None:
    table = _table()
    [validation] = table["validations"]
    assert table["ref"] == f"{NAMESPACE}.declared_assets"
    assert validation["id"] == "odd.tse_candidate_assets.x2026_AC.declared_assets"
    assert validation["compare"] == "exact"
    assert f"'{ZIP_URL.format(year=2026)}/bem_candidato_2026_AC.csv'" in validation["direct_sql"]
    assert f"FROM {validation['id']}" in validation["odd_sql"]
    assert "read_csv" not in validation["odd_sql"]
    assert "DS_BEM_CANDIDATO" not in validation["direct_sql"]
    assert "description" not in validation["odd_sql"]


@pytest.mark.parametrize("year", YEARS)
def test_discovery_reads_one_state_file(year: int) -> None:
    path = _path(f"x{year}_ac")
    assert f"'{ZIP_URL.format(year=year)}/bem_candidato_{year}_AC.csv'" in path
    assert "BRASIL" not in path
    assert "delim = chr(59), quote = '\"', header = true" in path
    # Plain latin-1 and windows-1252 fail on some of the older files.
    assert "encoding = 'windows-1252-2000'" in path


def test_source_sql_passes_the_native_policy() -> None:
    source = _source()
    for sql in (source["discovery"]["discover_sql"], source["release"]["latest"]["resolve_sql"]):
        assert sql.rstrip().rstrip(";").count(";") == 0
        assert not set(re.findall(r"[a-z0-9]+", sql.lower())) & BLOCKED_TOKENS
    assert ";" not in _path("x2026_AC")


@pytest.mark.parametrize("release", ["x2025_AC", "x2004_AC", "x2028_AC", "x2026_ZZ", "x2026_BRASIL", "2026_AC", "latest"])
def test_unknown_release_has_no_table(release: str) -> None:
    assert _discover(release) == []


@pytest.mark.parametrize("state", ["BR", "DF"])
def test_president_and_federal_district_only_in_general_elections(state: str) -> None:
    years = [year for year in YEARS if _discover(f"x{year}_{state}")]
    assert years == [2006, 2010, 2014, 2018, 2022, 2026]


@pytest.mark.parametrize("year", YEARS)
def test_every_layout_gives_the_same_typed_columns(year: int) -> None:
    assert list(_read(year).values()) == [
        year, 619, "Eleições Municipais", datetime.date(2024, 10, 6), False, "AC", "01392", "RIO BRANCO",
        10002532416, 3, 12, "Casa", "CASA", Decimal("297185.71"), datetime.date(2026, 12, 30),
    ]  # fmt: skip


@pytest.mark.parametrize("text", ["#NULO", "#NULO#", "", " \r\n\t"])
def test_missing_description_becomes_null(text: str) -> None:
    assert _read(2018, DS_BEM_CANDIDATO=text)["description"] is None


def test_supplementary_election_is_marked() -> None:
    assert _read(2024, CD_TIPO_ELEICAO="1")["is_supplementary"] is True
    # 2006 has the code 0 for its only, regular election.
    assert _read(2006, CD_TIPO_ELEICAO="0")["is_supplementary"] is False


def test_negative_value_is_kept_and_bad_value_fails() -> None:
    assert _read(2026, VR_BEM_CANDIDATO="-1199,67")["value_brl"] == Decimal("-1199.67")
    with pytest.raises(duckdb.ConversionException):
        _read(2026, VR_BEM_CANDIDATO="n/a")


def test_warnings_cover_pitfalls() -> None:
    warnings = " ".join(_table()["warnings"])
    for part in (
        "SET VARIABLE tse_candidate_assets_release = 'x2024_SP'",
        "R$1,109,124,020",
        "has no assets listed",
        "use state, electoral_unit_code and candidate_id together",
        "keep one row per SQ_CANDIDATO before the join",
        "asset types can be used only from 2010",
        "do not publish addresses",
        "WHERE NOT is_supplementary",
    ):
        assert part in warnings
