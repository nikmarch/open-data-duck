from __future__ import annotations

import json
import re
from pathlib import Path

import duckdb

from odd.registry import load_registry
from odd.source_coverage import classify_source, load_plan, source_categories

ROW_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "ibge.localidades"
NAMESPACE = "odd.ibge.latest"
API_BASE = "https://servicodados.ibge.gov.br/api/v1/localidades/"
ENDPOINTS = {
    "municipalities": "municipios",
    "districts": "distritos",
    "subdistricts": "subdistritos",
}
# Upstream hyphenated key -> facade snake_case column, in upstream order.
HIERARCHY_COLUMNS = [
    ("municipio-id", "municipio_id"),
    ("municipio-nome", "municipio_nome"),
    ("microrregiao-id", "microrregiao_id"),
    ("microrregiao-nome", "microrregiao_nome"),
    ("mesorregiao-id", "mesorregiao_id"),
    ("mesorregiao-nome", "mesorregiao_nome"),
    ("regiao-imediata-id", "regiao_imediata_id"),
    ("regiao-imediata-nome", "regiao_imediata_nome"),
    ("regiao-intermediaria-id", "regiao_intermediaria_id"),
    ("regiao-intermediaria-nome", "regiao_intermediaria_nome"),
    ("UF-id", "uf_id"),
    ("UF-sigla", "uf_sigla"),
    ("UF-nome", "uf_nome"),
    ("regiao-id", "regiao_id"),
    ("regiao-sigla", "regiao_sigla"),
    ("regiao-nome", "regiao_nome"),
]
COLUMNS = {
    "municipalities": HIERARCHY_COLUMNS,
    "districts": [("distrito-id", "distrito_id"), ("distrito-nome", "distrito_nome")] + HIERARCHY_COLUMNS,
    "subdistricts": [
        ("subdistrito-id", "subdistrito_id"),
        ("subdistrito-nome", "subdistrito_nome"),
        ("distrito-id", "distrito_id"),
        ("distrito-nome", "distrito_nome"),
    ]
    + HIERARCHY_COLUMNS,
}
VALIDATION_FILTERS = {
    "municipalities": ("WHERE uf_sigla = 'AC'", "ORDER BY municipio_id", ["municipio_id"]),
    "districts": ("WHERE uf_sigla = 'AC'", "ORDER BY distrito_id", ["distrito_id"]),
    "subdistricts": ("WHERE municipio_id = 3304557", "ORDER BY subdistrito_id", ["subdistrito_id"]),
}
# Mirrors the native ValidateSourceControlledSql token blocklist for source-controlled SQL.
BLOCKED_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
    "getvariable", "current_setting", "duckdb_settings", "duckdb_secrets",
}


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _tables() -> dict[str, dict]:
    return {table["id"]: table for table in _source()["tables"]}


def _discovery_rows() -> dict[str, tuple]:
    discover_sql = _source()["discovery"]["discover_sql"]
    rows = duckdb.connect().execute(discover_sql.rstrip().rstrip(";")).fetchall()
    return {row[0]: row for row in rows}


def _url(table_id: str) -> str:
    return f"{API_BASE}{ENDPOINTS[table_id]}?view=nivelado"


def _expected_select(table_id: str) -> str:
    renames = ", ".join(f'"{upstream}" AS {facade}' for upstream, facade in COLUMNS[table_id])
    return f"SELECT {renames} FROM read_json('{_url(table_id)}')"


def test_ibge_localidades_is_a_keyless_json_api_source_under_the_ibge_prefix() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["authority"].startswith("Instituto Brasileiro de Geografia e Estatística (IBGE)")
    assert "Divisão Territorial Brasileira" in source["authority"]
    assert "servicodados.ibge.gov.br/api/v1/localidades" in source["authority"]
    # Same LAI / Decreto 8.777 open-data basis as ibge.sidra; IBGE's own terms page.
    assert source["license_url"] == "https://biblioteca.ibge.gov.br/biblioteca-servicos.html"
    assert source["attribution"].startswith("Source: IBGE, API de Localidades")
    assert "Lei 12.527/2011" in source["attribution"]
    assert "snake_case" in source["attribution"]
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert "auth" not in source
    assert "http" not in source
    assert source["release"]["latest"] == {
        "method": "static-rest-json-array",
        "url": _url("municipalities"),
    }
    assert source["discovery"]["namespace"] == NAMESPACE
    assert "force_download" not in source["discovery"]
    assert list(_tables()) == list(ENDPOINTS)
    for legacy_field in ("duckdb", "description", "homepage", "ai", "tags", "topics"):
        assert legacy_field not in source


def test_ibge_localidades_owns_the_ibge_namespace_and_sidra_keeps_its_own() -> None:
    registry = load_registry(REGISTRY_PATH)
    by_namespace: dict[str, list[str]] = {}
    for source in registry["sources"]:
        namespace = (source.get("discovery") or {}).get("namespace")
        if namespace in {NAMESPACE, "odd.ibge_sidra.latest"}:
            by_namespace.setdefault(namespace, []).extend(table["ref"] for table in source["tables"])
    assert by_namespace[NAMESPACE] == [f"{NAMESPACE}.{table_id}" for table_id in ENDPOINTS]
    assert all(ref.startswith("odd.ibge_sidra.latest.") for ref in by_namespace["odd.ibge_sidra.latest"])
    assert not set(by_namespace[NAMESPACE]) & set(by_namespace["odd.ibge_sidra.latest"])


def test_ibge_localidades_discovery_is_safe_source_controlled_sql() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]

    assert not set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower())) & BLOCKED_TOKENS
    assert discover_sql.strip().count(";") == 1 and discover_sql.strip().endswith(";")
    assert "http://" not in discover_sql

    rows = _discovery_rows()
    assert list(rows) == list(ENDPOINTS)
    for table_id, (name, reader, path) in rows.items():
        assert name == table_id
        assert reader == "sql"
        assert ";" not in path
        assert not set(re.findall(r"[A-Za-z0-9_]+", path.lower())) & BLOCKED_TOKENS
        assert path == _expected_select(table_id)
        assert "view=nivelado" in path


def test_ibge_localidades_facade_renames_hyphenated_keys_to_snake_case(tmp_path: Path) -> None:
    # A two-row slice of /municipios?view=nivelado with the real upstream keys,
    # including the NULL 1989 micro/meso-region of Boa Esperança do Norte - MT.
    records = [
        {
            "municipio-id": 1200013, "municipio-nome": "Acrelândia",
            "microrregiao-id": 12004, "microrregiao-nome": "Rio Branco",
            "mesorregiao-id": 1202, "mesorregiao-nome": "Vale do Acre",
            "regiao-imediata-id": 120001, "regiao-imediata-nome": "Rio Branco",
            "regiao-intermediaria-id": 1201, "regiao-intermediaria-nome": "Rio Branco",
            "UF-id": 12, "UF-sigla": "AC", "UF-nome": "Acre",
            "regiao-id": 1, "regiao-sigla": "N", "regiao-nome": "Norte",
        },
        {
            "municipio-id": 5101837, "municipio-nome": "Boa Esperança do Norte",
            "microrregiao-id": None, "microrregiao-nome": None,
            "mesorregiao-id": None, "mesorregiao-nome": None,
            "regiao-imediata-id": 510008, "regiao-imediata-nome": "Sorriso",
            "regiao-intermediaria-id": 5103, "regiao-intermediaria-nome": "Sinop",
            "UF-id": 51, "UF-sigla": "MT", "UF-nome": "Mato Grosso",
            "regiao-id": 5, "regiao-sigla": "CO", "regiao-nome": "Centro-Oeste",
        },
    ]
    json_path = tmp_path / "municipios.json"
    json_path.write_text(json.dumps(records, ensure_ascii=False), encoding="utf-8")

    path = _discovery_rows()["municipalities"][2]
    local_sql = path.replace(_url("municipalities"), str(json_path))
    result = duckdb.connect().execute(f"{local_sql} ORDER BY municipio_id")

    assert [d[0] for d in result.description] == [facade for _, facade in COLUMNS["municipalities"]]
    types = {d[0]: str(d[1]) for d in result.description}
    assert types["municipio_id"] == "BIGINT" and types["uf_sigla"] == "VARCHAR"
    assert result.fetchall() == [
        (1200013, "Acrelândia", 12004, "Rio Branco", 1202, "Vale do Acre", 120001, "Rio Branco", 1201, "Rio Branco",
         12, "AC", "Acre", 1, "N", "Norte"),
        (5101837, "Boa Esperança do Norte", None, None, None, None, 510008, "Sorriso", 5103, "Sinop",
         51, "MT", "Mato Grosso", 5, "CO", "Centro-Oeste"),
    ]


def test_ibge_localidades_tables_have_matching_validation_pairs() -> None:
    rows = _discovery_rows()
    for table_id, table in _tables().items():
        ref = f"{NAMESPACE}.{table_id}"
        assert table["ref"] == ref
        assert list(table["columns_hint"]) == [facade for _, facade in COLUMNS[table_id]]
        assert table["rows_basis"] == "full"
        assert ROW_DATE.fullmatch(table["rows_as_of"])
        assert isinstance(table["rows_estimate"], int) and table["rows_estimate"] > 0

        (validation,) = table["validations"]
        assert validation["id"] == ref
        assert validation["release"] == "latest"
        # The DTB endpoints are republished in place with no version in the URL.
        assert validation["source_release_floats"] is True
        assert "source_release" not in validation
        assert validation["compare"] == "exact"
        where, order_by, order_columns = VALIDATION_FILTERS[table_id]
        assert validation["order_by"] == order_columns
        assert validation["limit"] == 5

        direct_sql = validation["direct_sql"]
        odd_sql = validation["odd_sql"]
        assert "INSTALL httpfs; LOAD httpfs;" in direct_sql
        assert "ATTACH ':memory:' AS odd (TYPE open_data_duck);" in odd_sql
        assert "read_json" not in odd_sql
        assert "-" not in odd_sql.split("ATTACH", 1)[1].replace("open_data_duck", "")
        assert f"FROM {ref}\n" in odd_sql
        # The control query wraps the exact facade SELECT so both sides rename the same way.
        assert f"FROM ({rows[table_id][2]})\n" in direct_sql
        assert _url(table_id) in direct_sql
        for sql in (direct_sql, odd_sql):
            assert f"\n{where}\n{order_by}\nLIMIT 5;" in sql

        def select_and_tail(sql: str) -> str:
            start = sql.index("\nSELECT ")
            select = sql[start : sql.index("\n", start + 1)]
            return select + sql[sql.index("\nWHERE ") :]

        assert select_and_tail(direct_sql) == select_and_tail(odd_sql)

    assert _tables()["municipalities"]["rows_estimate"] > 0
    assert _tables()["districts"]["rows_estimate"] > 0
    assert _tables()["subdistricts"]["rows_estimate"] > 0


def test_ibge_localidades_warnings_cover_the_pitfalls() -> None:
    tables = _tables()
    for table in tables.values():
        warnings = "\n".join(table["warnings"])
        assert "Smoke sample on 2026-12-22" in warnings
        assert "snake_case" in warnings
        assert "view=nivelado" in warnings
        assert "HEAD" in warnings and "405" in warnings
        assert "Overlap:" in warnings
        assert "regiao_imediata_id" in table["columns_hint"]
        assert "uf_sigla" in table["columns_hint"]
    municipalities = "\n".join(tables["municipalities"]["warnings"])
    assert "ibge.sidra" in municipalities
    assert "municipio_id // 10" in municipalities
    assert "5101837" in municipalities
    assert "1200013 Acrelândia" in municipalities
    districts = "\n".join(tables["districts"]["warnings"])
    assert "Do not count districts" in districts
    assert "São Paulo (3550308) has 96 districts" in districts
    assert "distrito_id // 100 = municipio_id" in tables["districts"]["columns_hint"]["distrito_id"]
    subdistricts = "\n".join(tables["subdistricts"]["warnings"])
    assert "only 54 municipalities" in subdistricts
    assert "LEFT JOIN" in subdistricts
    assert "33045570510 Copacabana" in subdistricts


def test_ibge_localidades_is_classified_as_emerging_national() -> None:
    plan = load_plan(Path("docs/source-coverage.yml"))
    assert classify_source(SOURCE_ID, source_categories(SOURCE_ID), plan.classify)[1] == "emerging-national"
