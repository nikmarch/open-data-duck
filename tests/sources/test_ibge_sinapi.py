from __future__ import annotations

import json
from pathlib import Path

import duckdb

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "ibge.sinapi"
REF = "odd.ibge_sinapi.latest.cost_per_m2"
API_BASE = "https://servicodados.ibge.gov.br/api/v3/agregados/2296/periodos"
TERRITORIES = "localidades=N1%5Ball%5D%7CN2%5Ball%5D%7CN3%5Ball%5D"
URLS = [
    f"{API_BASE}/201209-209912/variaveis/48%7C2119%7C2120%7C1196%7C1197%7C1198?{TERRITORIES}",
    f"{API_BASE}/198603-209912/variaveis/49?{TERRITORIES}",
    f"{API_BASE}/199406-209912/variaveis/1193%7C1232?{TERRITORIES}",
]
COLUMNS = [
    "variavel_id",
    "variavel",
    "unidade",
    "localidade_nivel",
    "localidade_id",
    "localidade_nome",
    "periodo",
    "valor",
]


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _facade_sql() -> str:
    discover_sql = _source()["discovery"]["discover_sql"]
    ((name, reader, path),) = duckdb.connect().execute(discover_sql).fetchall()
    assert (name, reader) == ("cost_per_m2", "sql")
    return path


def _payload(variable: str, unit: str, series: list[tuple[str, str, str, dict[str, str]]]) -> list[dict]:
    return [
        {
            "id": variable,
            "variavel": f"variable {variable}",
            "unidade": unit,
            "resultados": [
                {
                    "classificacoes": [],
                    "series": [
                        {"localidade": {"id": id_, "nivel": {"id": level, "nome": level}, "nome": name}, "serie": serie}
                        for level, id_, name, serie in series
                    ],
                }
            ],
        }
    ]


def test_ibge_sinapi_is_a_no_key_json_api_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["categories"][0] == "property-housing"
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert "auth" not in source
    assert "IBGE" in source["attribution"]
    assert source["discovery"]["namespace"] == "odd.ibge_sinapi.latest"
    assert source["release"]["latest"]["url"] == URLS[0]
    assert [table["ref"] for table in source["tables"]] == [REF]


def test_ibge_sinapi_facade_unpivots_period_keys(tmp_path: Path) -> None:
    payloads = [
        _payload("48", "Reais", [("N1", "1", "Brasil", {"202610": "2005.57", "202611": "2010.15"})]),
        _payload("49", "Número-índice", [("N3", "17", "Tocantins", {"199405": "...", "199406": "100000000.00"})]),
        _payload("1193", "Número-índice", [("N2", "1", "Norte", {"202611": "860.34"})]),
    ]
    sql = _facade_sql()
    for index, (url, payload) in enumerate(zip(URLS, payloads, strict=True)):
        fixture = tmp_path / f"{index}.json"
        fixture.write_text(json.dumps(payload), encoding="utf-8")
        assert sql.count(f"'{url}'") == 1
        sql = sql.replace(url, str(fixture))
    assert "https://" not in sql

    result = duckdb.connect().execute(f"SELECT * FROM ({sql}) ORDER BY variavel_id, periodo")
    assert [column[0] for column in result.description] == COLUMNS
    assert result.fetchall() == [
        ("1193", "variable 1193", "Número-índice", "N2", "1", "Norte", "202611", 860.34),
        ("48", "variable 48", "Reais", "N1", "1", "Brasil", "202610", 2005.57),
        ("48", "variable 48", "Reais", "N1", "1", "Brasil", "202611", 2010.15),
        ("49", "variable 49", "Número-índice", "N3", "17", "Tocantins", "199405", None),
        ("49", "variable 49", "Número-índice", "N3", "17", "Tocantins", "199406", 100000000.0),
    ]


def test_ibge_sinapi_validation_pair_and_warnings() -> None:
    (table,) = _source()["tables"]
    assert list(table["columns_hint"]) == COLUMNS

    (validation,) = table["validations"]
    assert validation["id"] == REF
    assert validation["compare"] == "exact"
    assert validation["order_by"] == ["variavel_id", "localidade_nome"]
    assert f"{API_BASE}/202611/variaveis/48%7C1198?" in validation["direct_sql"]
    assert f"FROM {REF}" in validation["odd_sql"]

    warnings = "\n".join(table["warnings"])
    assert "201208" in warnings and "1,000,000" in warnings
    assert "filter variavel_id" in warnings
    assert "localidade_nivel plus localidade_id" in warnings
