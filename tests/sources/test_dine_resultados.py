from __future__ import annotations

import json
import re
from pathlib import Path

import duckdb
import yaml

from odd.registry import load_registry
from odd.source_coverage import source_categories


REGISTRY_PATH = Path("registry/sources.yml")
COVERAGE_PLAN_PATH = Path("docs/source-coverage.yml")
SOURCE_IDS = {"dine.resultados_2023": "odd.dine.x2023", "dine.resultados_2025": "odd.dine.x2025"}
ZIP_2023_RUNOFF = "https://www.argentina.gob.ar/sites/default/files/2023_segundavuelta.zip"
ZIP_2023_GENERAL = "https://www.argentina.gob.ar/sites/default/files/2023_generales_1.zip"
ZIP_2025 = (
    "https://datos.mininterior.gob.ar/dataset/947e871a-650e-4b63-8939-ecb29acb717c"
    "/resource/a24110fb-bfcf-47a6-8aa7-2e53dab9caf5/download/elecciones_legislativas_2025.zip"
)
MEMBERS = {
    "runoff_mesa": f"zip://{ZIP_2023_RUNOFF}/2023_segundavuelta/ResultadosElectorales_2023_SegundaVuelta.csv",
    "general_mesa": f"zip://{ZIP_2023_GENERAL}/2023_Generales/ResultadoElectorales_2023_Generales.csv",
    "legislative_mesa": f"zip://{ZIP_2025}/resultados2025.csv",
    "polling_places": f"zip://{ZIP_2025}/localesDeVotacionyMesas.csv",
}
TABLES_BY_SOURCE = {
    "dine.resultados_2023": ["runoff_mesa", "general_mesa"],
    "dine.resultados_2025": ["legislative_mesa", "polling_places"],
}
RESULT_COLUMNS = {
    "año", "eleccion_tipo", "eleccion_id", "recuento_id", "recuento_tipo", "padron_tipo", "distrito_id",
    "distrito_nombre", "seccionprovincial_id", "seccionprovincial_nombre", "seccion_id", "seccion_nombre",
    "circuito_id", "circuito_nombre", "mesa_id", "mesa_tipo", "mesa_electores", "cargo_id", "cargo_nombre",
    "agrupacion_id", "agrupacion_nombre", "lista_numero", "lista_nombre", "votos_tipo", "votos_cantidad",
}
BLOCKED_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
    "getvariable", "current_setting", "duckdb_settings", "duckdb_secrets",
}


def _sources() -> dict[str, dict]:
    registry = load_registry(REGISTRY_PATH)
    return {source["id"]: source for source in registry["sources"] if source["id"] in SOURCE_IDS}


def _tables() -> dict[str, dict]:
    return {table["id"]: table for source in _sources().values() for table in source["tables"]}


def _discovery_rows(source: dict) -> dict[str, tuple]:
    discover_sql = source["discovery"]["discover_sql"]
    rows = duckdb.connect().execute(discover_sql.rstrip().rstrip(";")).fetchall()
    return {row[0]: row for row in rows}


def test_dine_sources_are_pinned_cc_by_zipfs_releases() -> None:
    sources = _sources()
    assert set(sources) == set(SOURCE_IDS)
    for source_id, source in sources.items():
        assert source["status"] == "candidate"
        assert source["source_type"] == "other"
        assert source["authority"].startswith("Dirección Nacional Electoral (DINE)")
        assert source["license_url"] == "https://creativecommons.org/licenses/by/4.0/"
        assert source["attribution"].startswith("Fuente: Dirección Nacional Electoral (DINE)")
        assert "CC BY 4.0" in source["attribution"]
        assert "escrutinio provisorio" in source["attribution"]
        assert source["requirements"] == {"duckdb_extensions": [{"name": "zipfs", "repository": "community"}]}
        assert source["release"]["latest"]["method"] == "static-zip-member"
        assert source["discovery"]["namespace"] == SOURCE_IDS[source_id]
        assert [table["id"] for table in source["tables"]] == TABLES_BY_SOURCE[source_id]
        for legacy_field in ("duckdb", "description", "homepage", "ai", "tags", "topics"):
            assert legacy_field not in source

    assert sources["dine.resultados_2023"]["release"]["latest"]["url"] == ZIP_2023_RUNOFF
    assert sources["dine.resultados_2023"]["release"]["latest"]["source_release"] == "2023"
    assert sources["dine.resultados_2025"]["release"]["latest"]["url"] == ZIP_2025
    assert sources["dine.resultados_2025"]["release"]["latest"]["source_release"] == "2025"


def test_dine_tables_have_pinned_validation_pairs_per_member() -> None:
    sources = _sources()
    for source_id, source in sources.items():
        namespace = SOURCE_IDS[source_id]
        release = namespace.rsplit(".", 1)[1]
        rows = _discovery_rows(source)
        for table in source["tables"]:
            [validation] = table["validations"]
            options = json.loads(rows[table["id"]][4])

            assert table["ref"] == f"{namespace}.{table['id']}"
            assert validation["id"] == table["ref"]
            assert validation["release"] == release
            assert validation["source_release"] == release.lstrip("x")
            assert validation["compare"] == "exact"
            assert validation["limit"] >= 5
            assert f"'{MEMBERS[table['id']]}'" in validation["direct_sql"]
            assert "INSTALL zipfs FROM community" in validation["direct_sql"]
            assert "header = true" in validation["direct_sql"]
            assert f"FROM {table['ref']}" in validation["odd_sql"]
            assert "read_csv" not in validation["odd_sql"]
            assert "zipfs" not in validation["odd_sql"]
            assert "ORDER BY" in validation["odd_sql"]
            for column, column_type in options["columns"].items():
                assert f"'{column}': '{column_type}'" in validation["direct_sql"]
            assert table["rows_basis"] == "full"
            assert table["rows_estimate"] > 100_000


def test_dine_discovery_rows_are_safe_and_pin_every_column() -> None:
    for source_id, source in _sources().items():
        discover_sql = source["discovery"]["discover_sql"]
        tokens = set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower()))
        assert not tokens & BLOCKED_TOKENS
        assert discover_sql.rstrip().rstrip(";").count(";") == 0

        rows = _discovery_rows(source)
        assert list(rows) == TABLES_BY_SOURCE[source_id]
        for name, row in rows.items():
            _name, reader, path, layer, reader_options = row
            assert (reader, path, layer) == ("read_csv", MEMBERS[name], None)
            options = json.loads(reader_options)
            assert set(options) == {"header", "columns"}
            assert options["header"] is True
            columns = options["columns"]
            assert list(columns)[0] == "año"
            assert columns["mesa_electores"] == "BIGINT"
            # The ZIP members are addressed by exact name: the 2025 archive also
            # carries __MACOSX/._* resource forks and the 2023 member names differ
            # by one letter (ResultadosElectorales_ vs ResultadoElectorales_).
            assert "*" not in path


def test_dine_result_tables_pin_the_shared_field_standard_in_file_order() -> None:
    sources = _sources()
    columns = {
        name: json.loads(row[4])["columns"]
        for source in sources.values()
        for name, row in _discovery_rows(source).items()
    }

    runoff, general, legislative = columns["runoff_mesa"], columns["general_mesa"], columns["legislative_mesa"]
    assert set(runoff) == RESULT_COLUMNS | {"estado_final"}
    assert set(general) == RESULT_COLUMNS
    assert set(legislative) == RESULT_COLUMNS | {"estado_final"}
    # Column order differs between the three files, so each table has its own map.
    assert list(runoff)[:6] == ["año", "eleccion_tipo", "eleccion_id", "recuento_id", "recuento_tipo", "padron_tipo"]
    assert list(general)[:6] == ["año", "eleccion_tipo", "eleccion_id", "recuento_tipo", "recuento_id", "padron_tipo"]
    assert list(legislative)[-3:] == ["estado_final", "eleccion_id", "recuento_id"]
    for table_columns in (runoff, general, legislative):
        assert table_columns["distrito_id"] == "BIGINT"
        assert table_columns["seccion_id"] == "BIGINT"
        assert table_columns["mesa_id"] == "BIGINT"
        assert table_columns["circuito_id"] == "VARCHAR"
        assert table_columns["seccionprovincial_id"] == "VARCHAR"
        assert table_columns["lista_numero"] == "VARCHAR"
        assert table_columns["votos_cantidad"] == "BIGINT"
        assert table_columns["agrupacion_id"] == "BIGINT"

    places = columns["polling_places"]
    assert len(places) == 17
    assert (places["distrito_id"], places["seccion_id"], places["mesa_id"]) == ("VARCHAR", "VARCHAR", "VARCHAR")
    assert places["mesa_electores"] == "BIGINT"
    assert "circuito_id" not in places


def test_dine_columns_hints_match_readers_and_warn_about_the_provisional_count() -> None:
    sources = _sources()
    tables = _tables()
    for source in sources.values():
        rows = _discovery_rows(source)
        for name, row in rows.items():
            table = tables[name]
            assert list(table["columns_hint"]) == list(json.loads(row[4])["columns"])
            warnings = "\n".join(table["warnings"])
            assert "zipfs availability" in warnings
            assert '"año"' in warnings
            if name != "polling_places":
                assert "escrutinio provisorio" in warnings
                assert "POSITIVO" in warnings
                assert "(distrito_id, seccion_id, circuito_id, mesa_id)" in warnings
            ask_for = "\n".join(table["ask_for"])
            assert "distrito_id" in ask_for
            assert "limit" in ask_for

    assert "NO ESCRUTADO" in "\n".join(tables["runoff_mesa"]["warnings"])
    general_warnings = "\n".join(tables["general_mesa"]["warnings"])
    assert "1.08 GB" in general_warnings
    assert "cargo_id AND distrito_id" in general_warnings
    assert "CREATE TABLE AS" in general_warnings
    legislative_warnings = "\n".join(tables["legislative_mesa"]["warnings"])
    assert "__MACOSX" in legislative_warnings
    assert "label mapping" in legislative_warnings
    places_warnings = "\n".join(tables["polling_places"]["warnings"])
    assert "localvotacion_geolat" in places_warnings
    assert "empty" in places_warnings
    assert "CAST(distrito_id AS BIGINT)" in places_warnings


def test_dine_prefix_is_classified_as_emerging_national_elections() -> None:
    plan = yaml.safe_load(COVERAGE_PLAN_PATH.read_text(encoding="utf-8"))
    assert plan["classify"]["dine."] == "emerging-national"
    assert source_categories("dine.resultados_2023")[0] == "elections"
