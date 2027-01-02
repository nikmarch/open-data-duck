from __future__ import annotations

import datetime
import re
from pathlib import Path

import duckdb
import pytest

from odd.registry import load_registry
from odd.source_sql_policy import check_source_sql

SOURCE_ID = "tse.complaints"
NAMESPACE = "odd.tse_complaints.latest"
ZIP_URL = "zip://https://cdn.tse.jus.br/estatistica/sead/odsele/denuncia/denuncia_{year}.zip"
YEARS = [2016, 2018, 2020, 2022, 2024]
# Words the native source SQL policy rejects, also inside string literals.
BLOCKED_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
}  # fmt: skip

UPSTREAM = {
    "DT_GERACAO": "01/01/2027",
    "HH_GERACAO": "08:00:06",
    "AA_ELEICAO": "2024",
    "DS_ELEICAO": "Eleições Municipais 2024 - 1° Turno",
    "SG_UF": "SP",
    "CD_MUNICIPIO": "71072",
    "NM_MUNICIPIO": "SÃO PAULO",
    "DS_CARGO": "VEREADOR",
    "TP_IRREGULARIDADE": "Outdoors e outdoors eletrônicos ",
    "DS_ORIGEM_DENUNCIA": "ANDROID",
    "DS_URL_PROCESSO_PJE": "https://consultaunificadapje.tse.jus.br/#/public/resultado/0600849-31.2024.6.05.0131",
    "ST_PETICIONAMENTO": "PETICIONADA NO PJE",
    "NR_PROCESSO_PJE": "0600849-31.2024.6.05.0131",
}


def _source() -> dict:
    registry = load_registry(Path("registry/sources.yml"))
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _table() -> dict:
    [table] = _source()["tables"]
    return table


def _path() -> str:
    [(name, reader, path)] = duckdb.connect().execute(_source()["discovery"]["discover_sql"]).fetchall()
    assert (name, reader) == ("complaints", "sql")
    return path


def _read(**changes: str) -> list[dict]:
    """Run the facade SQL on one upstream row, as text like read_csv returns it."""
    upstream = {**UPSTREAM, **changes}
    connection = duckdb.connect()
    columns = ", ".join(f'"{name}" VARCHAR' for name in upstream)
    marks = ", ".join("?" * len(upstream))
    connection.execute(f"CREATE TABLE file ({columns})")
    connection.execute(f"INSERT INTO file VALUES ({marks})", list(upstream.values()))
    sql, count = re.subn(r"read_csv\(\[.*all_varchar = true\)", "file", _path(), flags=re.DOTALL)
    assert count == 1
    result = connection.execute(sql)
    names = [column[0] for column in result.description]
    assert names == list(_table()["columns_hint"])
    return [dict(zip(names, row)) for row in result.fetchall()]


def test_source_metadata() -> None:
    source = _source()
    assert source["status"] == "candidate"
    assert source["categories"] == ["elections"]
    assert source["license_url"] == "https://opendefinition.org/licenses/cc-by/"
    for part in ("Tribunal Superior Eleitoral", "Pardal", "CC BY", "Changes:"):
        assert part in source["attribution"] or part in source["authority"]
    assert source["requirements"]["duckdb_extensions"] == ["httpfs", {"name": "zipfs", "repository": "community"}]
    assert source["discovery"]["namespace"] == NAMESPACE
    assert source["release"]["latest"]["source_release"] == "2016-2024"
    assert "resolve_sql" not in source["release"]["latest"]
    for legacy_field in ("duckdb", "description", "homepage", "ai", "tags", "topics"):
        assert legacy_field not in source


def test_validation_pair_uses_facade() -> None:
    table = _table()
    [validation] = table["validations"]
    assert table["ref"] == f"{NAMESPACE}.complaints"
    assert validation["id"] == table["ref"]
    assert validation["release"] == "latest"
    assert validation["source_release"] == "2016-2024"
    assert validation["compare"] == "exact"
    assert validation["limit"] == 5
    assert f"'{ZIP_URL.format(year=2024)}/denuncia_2024_BRASIL.csv'" in validation["direct_sql"]
    assert "TP_IRREGULARIDADE <> '#NULO'" in validation["direct_sql"]
    assert f"FROM {validation['id']}" in validation["odd_sql"]
    assert "WHERE election_year = 2024 AND irregularity IS NOT NULL" in validation["odd_sql"]
    assert "read_csv" not in validation["odd_sql"]


def test_discovery_reads_the_national_file_of_every_year() -> None:
    path = _path()
    for year in YEARS:
        assert f"'{ZIP_URL.format(year=year)}/denuncia_{year}_BRASIL.csv'" in path
    # 2014 has nine rows and is left out on purpose.
    assert "denuncia_2014" not in path
    assert path.count("zip://") == len(YEARS)
    assert "delim = chr(59), quote = '\"', header = true, encoding = 'latin-1', all_varchar = true" in path


def test_source_sql_passes_the_native_policy() -> None:
    source = _source()
    discover_sql = source["discovery"]["discover_sql"]
    assert discover_sql.rstrip().rstrip(";").count(";") == 0
    assert not set(re.findall(r"[a-z0-9_]+", discover_sql.lower())) & BLOCKED_TOKENS
    assert check_source_sql(SOURCE_ID, discover_sql) is False
    path = _path()
    assert ";" not in path
    assert check_source_sql(SOURCE_ID, path) is True


def test_upstream_row_gives_typed_english_columns() -> None:
    [row] = _read()
    assert list(row.values()) == [
        2024, "Eleições Municipais 2024 - 1° Turno", "SP", 71072, "SÃO PAULO", "VEREADOR",
        "Outdoors e outdoors eletrônicos", "ANDROID", "PETICIONADA NO PJE", "0600849-31.2024.6.05.0131",
        "https://consultaunificadapje.tse.jus.br/#/public/resultado/0600849-31.2024.6.05.0131",
        datetime.date(2027, 1, 1),
    ]  # fmt: skip


def test_nulo_markers_become_null() -> None:
    [row] = _read(
        TP_IRREGULARIDADE="#NULO", ST_PETICIONAMENTO="#NULO", NR_PROCESSO_PJE="#NULO", DS_URL_PROCESSO_PJE="#NULO"
    )
    assert [row[name] for name in ("irregularity", "status", "case_number", "case_url")] == [None] * 4


def test_withheld_stays_a_label() -> None:
    [row] = _read(TP_IRREGULARIDADE="Não divulgável", NR_PROCESSO_PJE="Não divulgável", DS_URL_PROCESSO_PJE="Não divulgável")
    assert (row["irregularity"], row["case_number"], row["case_url"]) == ("Não divulgável",) * 3


def test_party_complaints_keep_the_party_office() -> None:
    [row] = _read(DS_CARGO="PARTIDO/COLIGAÇÃO/FEDERAÇÃO", AA_ELEICAO="2016", DS_ELEICAO="Eleições Municipais 2016")
    assert (row["election_year"], row["election"], row["office"]) == (2016, "Eleições Municipais 2016", "PARTIDO/COLIGAÇÃO/FEDERAÇÃO")


def test_short_municipality_code_is_a_number() -> None:
    [row] = _read(CD_MUNICIPIO="3018", NM_MUNICIPIO="BOA VISTA", SG_UF="RR")
    assert (row["municipality_code"], row["municipality"], row["state"]) == (3018, "BOA VISTA", "RR")


def test_bad_year_fails_instead_of_becoming_null() -> None:
    with pytest.raises(duckdb.ConversionException):
        _read(AA_ELEICAO="n/a")


def test_warnings_cover_pitfalls() -> None:
    warnings = " ".join(_table()["warnings"])
    for part in (
        "not proven violations",
        "usable only for 2024",
        "irregularity IS NOT NULL",
        "Do not compare outcomes across years",
        "election LIKE 'Eleições Municipais 2024%'",
        "PARTIDO/COLIGAÇÃO/FEDERAÇÃO",
        "case_url pages",
        "not the IBGE code",
        "TSE still updates the files",
        "2014 is left out",
    ):
        assert part in warnings
