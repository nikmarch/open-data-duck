from __future__ import annotations

import re
from pathlib import Path

import duckdb

from odd.registry import load_registry
from odd.source_coverage import classify_source, load_plan, source_categories


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "secop.contratos-electronicos"
NAMESPACE = "odd.secop.latest"
REF = f"{NAMESPACE}.contracts"
EXPORT_URL = "https://www.datos.gov.co/resource/jbjy-vk9h.csv"
# Upstream columns that identify suppliers, their legal representatives or
# public officials, hold bank account data, or are free text that can name them.
EXCLUDED_COLUMNS = {
    "tipodocproveedor", "documento_proveedor", "proveedor_adjudicado", "codigo_proveedor",
    "nombre_representante_legal", "nacionalidad_representante_legal", "domicilio_representante_legal",
    "tipo_de_identificaci_n_representante_legal", "identificaci_n_representante_legal",
    "g_nero_representante_legal",
    "nombre_del_banco", "tipo_de_cuenta", "n_mero_de_cuenta",
    "nombre_ordenador_del_gasto", "tipo_de_documento_ordenador_del_gasto",
    "n_mero_de_documento_ordenador_del_gasto", "nombre_supervisor", "tipo_de_documento_supervisor",
    "n_mero_de_documento_supervisor", "nombre_ordenador_de_pago", "tipo_de_documento_ordenador_de_pago",
    "n_mero_de_documento_ordenador_de_pago",
    "objeto_del_contrato", "descripcion_del_proceso", "direcci_n_de_ejecuci_n_del_contrato",
}
BLOCKED_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
    "getvariable", "current_setting", "duckdb_settings", "duckdb_secrets",
}


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _discovery_row() -> tuple:
    discover_sql = _source()["discovery"]["discover_sql"]
    (row,) = duckdb.connect().execute(discover_sql.rstrip().rstrip(";")).fetchall()
    return row


def _selected_columns(sql: str) -> list[str]:
    match = re.search(r"\$select=([^&]+)&", sql)
    assert match is not None
    return match.group(1).split(",")


def test_secop_is_a_keyless_share_alike_socrata_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "socrata"
    assert source["license_url"] == "https://creativecommons.org/licenses/by-sa/4.0/"
    assert source["attribution"].startswith("Fuente: Agencia Nacional de Contratación Pública")
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert "auth" not in source
    assert source["geography"] == [{"level": "country", "code": "CO"}]
    assert source["release"]["latest"] == {"method": "static-soda-export", "url": EXPORT_URL}
    assert source["discovery"]["namespace"] == NAMESPACE
    assert [table["id"] for table in source["tables"]] == ["contracts"]


def test_secop_is_classified_as_emerging_national_fiscal() -> None:
    plan = load_plan(Path("docs/source-coverage.yml"))
    expected = ("finance-fiscal", "emerging-national")
    assert classify_source(SOURCE_ID, source_categories(SOURCE_ID), plan.classify) == expected


def test_secop_every_table_warns_about_licence_attribution_and_share_alike() -> None:
    for table in _source()["tables"]:
        (licence,) = [warning for warning in table["warnings"] if warning.startswith("License:")]
        assert "CC BY-SA 4.0" in licence
        assert "Fuente: Agencia Nacional de Contratación Pública - Colombia Compra Eficiente" in licence
        assert "derived database that you publish must stay under CC BY-SA 4.0" in licence


def test_secop_never_requests_identity_or_bank_columns() -> None:
    (table,) = _source()["tables"]
    _, _, path = _discovery_row()
    (validation,) = table["validations"]

    assert not EXCLUDED_COLUMNS & set(table["columns_hint"])
    for sql in (path, validation["direct_sql"], validation["odd_sql"]):
        assert not EXCLUDED_COLUMNS & set(re.findall(r"[a-z0-9_]+", sql.lower()))
    # The export is an allowlist, so new upstream columns cannot leak in.
    for sql in (path, validation["direct_sql"]):
        assert _selected_columns(sql) == list(table["columns_hint"])


def test_secop_facade_reads_a_bounded_day_with_declared_types(tmp_path: Path) -> None:
    name, reader, path = _discovery_row()
    assert (name, reader) == ("contracts", "sql")
    assert ";" not in path
    assert not set(re.findall(r"[a-z0-9_]+", path.lower())) & BLOCKED_TOKENS
    assert "fecha_de_firma%20%3E=%20%272025-01-02T00:00:00%27" in path
    assert "fecha_de_firma%20%3C%20%272025-01-03T00:00:00%27" in path
    assert "&$order=id_contrato&$limit=50000'" in path

    match = re.search(r"read_csv\('([^']+)'", path)
    assert match is not None
    columns = _selected_columns(path)
    values = {
        "id_contrato": "CO1.PCCNTR.1",
        "nit_entidad": "0123",
        "fecha_de_firma": "2025-01-02T14:02:59.596",
        "valor_del_contrato": "272910707.64",
        "dias_adicionados": "16",
    }
    header = ",".join(f'"{column}"' for column in columns)
    row = ",".join(f'"{values[column]}"' if column in values else "" for column in columns)
    sample = tmp_path / "sample.csv"
    sample.write_text(f"{header}\n{row}\n")

    relation = duckdb.connect().execute(path.replace(match.group(1), str(sample)))
    types = {column[0]: str(column[1]) for column in relation.description}
    assert list(types) == columns
    assert types["fecha_de_firma"] == "TIMESTAMP"
    assert types["valor_del_contrato"] == "DECIMAL(20,2)"
    result = dict(zip(columns, relation.fetchone()))
    assert result["nit_entidad"] == "0123"
    assert str(result["valor_del_contrato"]) == "272910707.64"
    assert result["ultima_actualizacion"] is None


def test_secop_table_has_matching_validation_pair() -> None:
    (table,) = _source()["tables"]
    assert table["ref"] == REF
    assert table["rows_basis"] == "sample"
    assert table["rows_estimate"] > 0
    assert any(warning.startswith("Fixed sample:") for warning in table["warnings"])

    (validation,) = table["validations"]
    assert validation["id"] == REF
    assert validation["source_release_floats"] is True
    direct_sql, odd_sql = validation["direct_sql"], validation["odd_sql"]
    assert EXPORT_URL in direct_sql
    assert f"FROM {REF}\n" in odd_sql
    assert "read_csv" not in odd_sql
    _, _, path = _discovery_row()
    assert path.removeprefix("SELECT * FROM ") in direct_sql
    assert direct_sql[direct_sql.index("GROUP BY") :] == odd_sql[odd_sql.index("GROUP BY") :]
