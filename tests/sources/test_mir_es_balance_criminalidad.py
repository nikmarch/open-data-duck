from __future__ import annotations

import re
from pathlib import Path

import duckdb

from odd.registry import load_registry
from odd.source_coverage import classify_source, load_plan

ROW_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")

REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "mir_es.balance_criminalidad"
NAMESPACE = "odd.mir_es.latest"
PORTAL = "https://estadisticasdecriminalidad.ses.mir.es"
BALANCES_URL = f"{PORTAL}/publico/portalestadistico/balances.html"
INDEX_URL = f"{PORTAL}/sec/dynPx/inebase/index.htm?type=pcaxis&path=/DatosBalanceAnt/{{release}}/&file=pcaxis"
CSV_BASE = f"{PORTAL}/sec/jaxiPx/files/_px/es/csv_bdsc"
PINNED_RELEASE = "20254"
# JaxiPx file ids of the full-year 2025 balance (20254), by table.
PINNED_FILES = {
    "known_offences_autonomous_community": "1509010",
    "known_offences_province": "1509011",
    "known_offences_municipality": "1509012",
}
TABLE_REFS = {table_id: f"{NAMESPACE}.{table_id}" for table_id in PINNED_FILES}
COMMON_COLUMNS = ["geography", "offence_code", "offence_type", "period", "year", "offences", "pct_change"]
MUNICIPALITY_COLUMNS = [
    "geography", "geography_level", "municipality_code", "offence_code", "offence_type", "period", "year",
    "offences", "pct_change",
]
# Mirrors ValidateSourceControlledSql in the native extension.
BLOCKED_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
    "getvariable", "current_setting", "duckdb_settings", "duckdb_secrets",
}
# The balance index page as the portal serves it: one <a class="titulo"> per
# table, the current balance under /DatosBalanceAct/, archived ones under
# /DatosBalanceAnt/. Trimmed to the anchors the discovery regex reads.
INDEX_HTML = """
<ul>
<li><a href="/sec/jaxiPx/Tabla.htm?path=/DatosBalanceAnt/l0/&amp;file=1509010.px&amp;L=0" data-tabla="1" class="titulo t2">Balance trimestral de Criminalidad 2025, 4º Trimestre. Comunidades y Ciudades Autónomas</a>
<a href="/sec/jaxiPx/dlgExport.htm?path=/DatosBalanceAnt//&file=1509011.px&nocab=1&L=0" class="thickbox" title="Descarga ficheros" role="button"><img src="/sec/menus/img/down.gif" alt="Descarga ficheros"></a></li>
<li><a href="/sec/jaxiPx/Tabla.htm?path=/DatosBalanceAnt/l0/&amp;file=1509011.px&amp;L=0" data-tabla="2" class="titulo t2">Balance trimestral de Criminalidad 2025, 4º Trimestre. Provincias</a></li>
<li><a href="/sec/jaxiPx/Tabla.htm?path=/DatosBalanceAct/l0/&amp;file=09009.px&amp;L=0" data-tabla="3" class="titulo t2">Balance trimestral de Criminalidad 2026, 3er Trimestre. Municipios mayores de 20.000 habitantes e islas</a></li>
</ul>
"""
BALANCES_HTML = """
<a href="/publico/portalestadistico/datos.html?type=jaxi&title=Cuarto trimestre&path=/DatosBalanceAnt/20244/">Cuarto trimestre</a>
<a href="/publico/portalestadistico/datos.html?type=jaxi&title=Tercer trimestre&path=/DatosBalanceAnt/20263/">Tercer trimestre</a>
<a href="/publico/portalestadistico/datos.html?type=jaxi&title=Primer trimestre&path=/DatosBalanceAnt/20261/">Primer trimestre</a>
<a href="/publico/portalestadistico/datos.html?type=jaxi&title=Cuarto trimestre&path=/DatosBalanceAnt/20254/">Cuarto trimestre</a>
"""
# A csv_bdsc file as served: ';'-delimited, header row, Spanish number formats,
# one group header (community) row, one province subtotal, one island, the
# national and abroad rows, a municipality, and the pre-2024 label forms
# ('- Municipio de', '-Municipio de', 'EN EL EXTRANJERO', unnumbered totals).
MUNICIPALITY_CSV = "\ufeff" + "\n".join(
    [
        "Geografía;Tipología penal;Periodos:;Total",
        "NACIONAL;III. TOTAL INFRACCIONES PENALES;enero-diciembre 2024;2.454.206",
        "NACIONAL;III. TOTAL INFRACCIONES PENALES;enero-diciembre 2025;2.474.156",
        "NACIONAL;III. TOTAL INFRACCIONES PENALES;Variación % 2025/2024;0,8",
        "ANDALUCÍA;I. CRIMINALIDAD CONVENCIONAL;enero-diciembre 2025;248.863",
        "Provincia de ALMERÍA;5.1.-Agresión sexual con penetración;enero-diciembre 2025;91",
        "Isla de Mallorca;7.1.-Robos con fuerza en domicilios;Variación % 2025/2024;-12,5",
        "28079 Madrid;1. Homicidios dolosos y asesinatos consumados;enero-diciembre 2024;10",
        "28079 Madrid;1. Homicidios dolosos y asesinatos consumados;enero-diciembre 2025;17",
        "28079 Madrid;1. Homicidios dolosos y asesinatos consumados;Variación % 2025/2024;70,0",
        "- Municipio de Madrid;12.-Estafas informáticas;enero-marzo 2016;1.234",
        "-Municipio de Sevilla;TOTAL INFRACCIONES PENALES;enero-diciembre 2021;45.678",
        "EN EL EXTRANJERO;Resto de infracciones penales;enero-diciembre 2021;7",
        "- Isla de Menorca;8.-HURTOS;Enero-marzo 2016;321",
        "FUERA DE ESPAÑA;1.-DELITOS Y FALTAS (EU);Enero-marzo 2016;4",
        "EXTRANJERA;II. CIBERCRIMINALIDAD (infracciones penales cometidas en/por medio ciber);enero-diciembre 2025;1.002",
    ]
)


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _tables() -> dict[str, dict]:
    return {table["id"]: table for table in _source()["tables"]}


def _tokens(sql: str) -> set[str]:
    return set(re.findall(r"[a-z0-9_]+", sql.lower()))


def _discover(connection: duckdb.DuckDBPyConnection, release: str, index_url: str) -> dict[str, tuple[str, str]]:
    """Run discover_sql with the index URL swapped for a local fixture file."""
    discover_sql = _source()["discovery"]["discover_sql"].replace("{release}", release)
    assert INDEX_URL.format(release=release) in discover_sql
    discover_sql = discover_sql.replace(INDEX_URL.format(release=release), index_url)
    rows = connection.execute(discover_sql.rstrip().rstrip(";")).fetchall()
    return {name: (reader, path) for name, reader, path in rows}


def test_mir_es_is_a_keyless_attribution_csv_source_with_quarterly_releases() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["categories"] == ["crime-justice"]
    assert source["geography"] == [{"level": "country", "code": "ES"}]
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["authority"].startswith("Ministerio del Interior, Secretaría de Estado de Seguridad")
    assert source["license_url"] == f"{PORTAL}/publico/portalestadistico/en/avisoLegal.html"
    assert source["attribution"].startswith("Source of data: Portal Estadístico de Criminalidad")
    assert "Law 37/2007" in source["attribution"]
    assert "auth" not in source
    for legacy_field in ("duckdb", "description", "homepage", "ai", "tags", "topics", "coverage", "cadence"):
        assert legacy_field not in source

    latest = source["release"]["latest"]
    assert latest["method"] == "html-listing"
    assert latest["url"] == BALANCES_URL
    assert f"read_text('{BALANCES_URL}')" in latest["resolve_sql"]
    assert "DatosBalanceAnt/([0-9]{5})/" in latest["resolve_sql"]
    assert source["release"]["pinned"] == {"duckdb_setting": "mir_es_balance_quarter", "example": PINNED_RELEASE}

    discovery = source["discovery"]
    assert discovery["namespace"] == NAMESPACE
    assert discovery["force_download"] is True
    assert INDEX_URL in discovery["discover_sql"]
    assert f"'{CSV_BASE}' || folder || file || '.csv_bdsc'" in discovery["discover_sql"]
    assert "delim = chr(59)" in discovery["discover_sql"]
    assert [table["id"] for table in source["tables"]] == list(PINNED_FILES)

    plan = load_plan(Path("docs/source-coverage.yml"))
    assert classify_source(SOURCE_ID, source["categories"], plan.classify) == ("crime-justice", "developed-national")


def test_mir_es_source_controlled_sql_stays_inside_the_native_boundary() -> None:
    source = _source()
    for sql in (source["release"]["latest"]["resolve_sql"], source["discovery"]["discover_sql"]):
        assert not BLOCKED_TOKENS & _tokens(sql), BLOCKED_TOKENS & _tokens(sql)
        assert ";" not in sql.rstrip().rstrip(";")


def test_mir_es_tables_carry_typed_columns_and_one_pinned_exact_validation() -> None:
    tables = _tables()
    for table_id, table_ref in TABLE_REFS.items():
        table = tables[table_id]
        expected_columns = MUNICIPALITY_COLUMNS if table_id == "known_offences_municipality" else COMMON_COLUMNS
        assert table["ref"] == table_ref
        assert list(table["columns_hint"]) == expected_columns
        assert table["rows_estimate"] > 0
        assert ROW_DATE.fullmatch(table["rows_as_of"])
        assert table["rows_basis"] == "full"
        assert set(table["key_columns"]) <= set(expected_columns)
        assert any("cumulative year-to-date" in warning for warning in table["warnings"])
        assert any("I + II = III" in warning for warning in table["warnings"])
        assert any("mir_es_balance_quarter" in warning for warning in table["warnings"])
        assert any("HEAD and ETag re-validation" in warning or "rejects re-validation of its ETag" in warning for warning in table["warnings"])

        [validation] = table["validations"]
        assert validation["id"] == table_ref
        assert validation["release"] == "latest"
        assert validation["source_release"] == PINNED_RELEASE
        assert validation["compare"] == "exact"
        assert validation["order_by"] == ["geography", "period"]

        direct_sql = validation["direct_sql"]
        assert direct_sql.startswith("INSTALL httpfs; LOAD httpfs;\n")
        assert f"read_csv('{CSV_BASE}/DatosBalanceAnt/l0/{PINNED_FILES[table_id]}.csv_bdsc'" in direct_sql
        assert "delim = ';'" in direct_sql
        assert "columns = {'geography': 'VARCHAR', 'offence_type': 'VARCHAR', 'period': 'VARCHAR', 'value': 'VARCHAR'}" in direct_sql
        assert "ORDER BY geography, period" in direct_sql
        assert f"LIMIT {validation['limit']};" in direct_sql

        odd_sql = validation["odd_sql"]
        assert odd_sql.startswith(
            "LOAD open_data_duck;\nATTACH ':memory:' AS odd (TYPE open_data_duck);\n"
            f"SET VARIABLE mir_es_balance_quarter = '{PINNED_RELEASE}';\n"
        )
        assert f"FROM {table_ref}" in odd_sql
        assert "offence_code = " in odd_sql
        assert "read_csv" not in odd_sql
        assert "httpfs" not in odd_sql
        assert "ORDER BY geography, period" in odd_sql
        assert f"LIMIT {validation['limit']};" in odd_sql


def test_mir_es_resolve_sql_picks_the_newest_balance_code(tmp_path: Path) -> None:
    balances = tmp_path / "balances.html"
    balances.write_text(BALANCES_HTML, encoding="utf-8")
    resolve_sql = _source()["release"]["latest"]["resolve_sql"].replace(f"'{BALANCES_URL}'", f"'{balances}'")

    assert duckdb.connect().execute(resolve_sql).fetchone() == ("20263",)


def test_mir_es_discovery_reads_folder_and_file_id_per_table_from_the_index(tmp_path: Path) -> None:
    index = tmp_path / "index.htm"
    index.write_text(INDEX_HTML, encoding="utf-8")
    connection = duckdb.connect()

    rows = _discover(connection, PINNED_RELEASE, str(index))

    assert list(rows) == sorted(PINNED_FILES)
    assert {reader for reader, _path in rows.values()} == {"sql"}
    assert f"read_csv('{CSV_BASE}/DatosBalanceAnt/l0/1509010.csv_bdsc'" in rows["known_offences_autonomous_community"][1]
    assert f"read_csv('{CSV_BASE}/DatosBalanceAnt/l0/1509011.csv_bdsc'" in rows["known_offences_province"][1]
    # The current balance lives in another folder; the facade follows the index.
    assert f"read_csv('{CSV_BASE}/DatosBalanceAct/l0/09009.csv_bdsc'" in rows["known_offences_municipality"][1]
    for _reader, path in rows.values():
        assert "delim = chr(59)" in path
        assert ";" not in path
        assert not BLOCKED_TOKENS & _tokens(path), BLOCKED_TOKENS & _tokens(path)
    assert "geography_level" not in rows["known_offences_province"][1]
    assert "geography_level" in rows["known_offences_municipality"][1]
    assert "municipality_code" in rows["known_offences_municipality"][1]


def test_mir_es_facade_sql_types_spanish_numbers_and_classifies_geography_rows(tmp_path: Path) -> None:
    index = tmp_path / "index.htm"
    index.write_text(INDEX_HTML, encoding="utf-8")
    csv_path = tmp_path / "09009.csv_bdsc"
    csv_path.write_text(MUNICIPALITY_CSV, encoding="utf-8")
    connection = duckdb.connect()
    _reader, path = _discover(connection, PINNED_RELEASE, str(index))["known_offences_municipality"]
    facade_sql = path.replace(f"{CSV_BASE}/DatosBalanceAct/l0/09009.csv_bdsc", str(csv_path))

    connection.execute(f"CREATE TABLE facade AS {facade_sql}")

    assert [row[0] for row in connection.execute("DESCRIBE facade").fetchall()] == MUNICIPALITY_COLUMNS
    types = dict(connection.execute("SELECT column_name, column_type FROM (DESCRIBE facade)").fetchall())
    assert types["year"] == "INTEGER"
    assert types["offences"] == "BIGINT"
    assert types["pct_change"] == "DOUBLE"
    assert types["municipality_code"] == "VARCHAR"

    rows = connection.execute(
        "SELECT geography, geography_level, municipality_code, offence_code, year, offences, pct_change"
        " FROM facade ORDER BY rowid"
    ).fetchall()
    assert rows == [
        ("NACIONAL", "national", None, "III", 2024, 2454206, None),
        ("NACIONAL", "national", None, "III", 2025, 2474156, None),
        ("NACIONAL", "national", None, "III", None, None, 0.8),
        ("ANDALUCÍA", "autonomous_community", None, "I", 2025, 248863, None),
        ("Provincia de ALMERÍA", "province", None, "5.1", 2025, 91, None),
        ("Isla de Mallorca", "island", None, "7.1", None, None, -12.5),
        ("28079 Madrid", "municipality", "28079", "1", 2024, 10, None),
        ("28079 Madrid", "municipality", "28079", "1", 2025, 17, None),
        ("28079 Madrid", "municipality", "28079", "1", None, None, 70.0),
        ("- Municipio de Madrid", "municipality", None, "12", 2016, 1234, None),
        ("-Municipio de Sevilla", "municipality", None, None, 2021, 45678, None),
        ("EN EL EXTRANJERO", "abroad", None, None, 2021, 7, None),
        ("- Isla de Menorca", "island", None, "8", 2016, 321, None),
        ("FUERA DE ESPAÑA", "abroad", None, "1", 2016, 4, None),
        ("EXTRANJERA", "abroad", None, "II", 2025, 1002, None),
    ]
    # The BOM on the first header cell is absorbed by the positional column list.
    assert connection.execute("SELECT count(*) FROM facade WHERE geography LIKE '\ufeff%'").fetchone() == (0,)
