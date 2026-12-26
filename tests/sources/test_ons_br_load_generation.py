from __future__ import annotations

from pathlib import Path

import duckdb

from odd.registry import load_registry
from odd.source_coverage import classify_source, load_plan, source_categories


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "ons_br.load-generation"
LOAD_REF = "odd.ons_br.latest.daily_load_by_subsystem"
GENERATION_REF = "odd.ons_br.latest.hourly_generation_by_plant"
LOAD_FOLDER = "s3://ons-aws-prod-opendata/dataset/carga_energia_di/"
GENERATION_FOLDER = "s3://ons-aws-prod-opendata/dataset/geracao_usina_2_ho/"
LOAD_COLUMNS = ["id_subsistema", "nom_subsistema", "din_instante", "val_cargaenergiamwmed"]
GENERATION_COLUMNS = [
    "din_instante",
    "id_subsistema",
    "nom_subsistema",
    "id_estado",
    "nom_estado",
    "cod_modalidadeoperacao",
    "nom_tipousina",
    "nom_tipocombustivel",
    "nom_usina",
    "id_ons",
    "ceg",
    "val_geracao",
    "file_year",
    "file_month",
]


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _tables() -> dict[str, dict]:
    return {table["id"]: table for table in _source()["tables"]}


def _discovered() -> dict[str, tuple[str, str]]:
    rows = duckdb.connect().execute(_source()["discovery"]["discover_sql"]).fetchall()
    return {name: (reader, path) for name, reader, path in rows}


def test_ons_br_load_generation_declares_two_tables_in_the_reservoirs_namespace() -> None:
    source = _source()
    tables = _tables()
    assert source["status"] == "candidate"
    assert source["license_url"] == "https://opendefinition.org/licenses/cc-by/"
    assert source["discovery"]["namespace"] == "odd.ons_br.latest"
    assert set(tables) == {"daily_load_by_subsystem", "hourly_generation_by_plant"}
    assert tables["daily_load_by_subsystem"]["ref"] == LOAD_REF
    assert tables["hourly_generation_by_plant"]["ref"] == GENERATION_REF
    assert list(tables["daily_load_by_subsystem"]["columns_hint"]) == LOAD_COLUMNS
    assert list(tables["hourly_generation_by_plant"]["columns_hint"]) == GENERATION_COLUMNS
    for table in tables.values():
        assert set(table["key_columns"]) <= set(table["columns_hint"])


def test_ons_br_load_generation_is_not_the_uk_statistics_office() -> None:
    """`ons.` is the UK Office for National Statistics; the prefixes must not mix."""
    plan = load_plan(Path("docs/source-coverage.yml"))
    assert classify_source(SOURCE_ID, source_categories(SOURCE_ID), plan.classify) == ("energy", "emerging-national")


def test_ons_br_load_generation_facades_cast_the_text_value_columns(tmp_path: Path) -> None:
    """The 2000-2021 files store the value as text and the newer ones as DOUBLE.

    The facade reads every file with union_by_name and casts to one DOUBLE column, with
    blanks as NULL. Checked on local files that copy the two upstream schemas.
    """
    discovered = _discovered()
    assert set(discovered) == {"daily_load_by_subsystem", "hourly_generation_by_plant"}
    con = duckdb.connect()
    for name, folder, pattern, column in (
        ("daily_load_by_subsystem", LOAD_FOLDER, "CARGA_ENERGIA_{period}.parquet", "val_cargaenergiamwmed"),
        ("hourly_generation_by_plant", GENERATION_FOLDER, "GERACAO_USINA-2_{period}.parquet", "val_geracao"),
    ):
        reader, path = discovered[name]
        assert reader == "sql"
        assert f"'{folder}" in path
        assert "union_by_name = true" in path
        assert f"TRY_CAST({column} AS DOUBLE) AS {column}" in path
        local = tmp_path / name
        local.mkdir()
        con.execute(
            f"COPY (SELECT TIMESTAMP '2015-06-01' AS din_instante, '12.5' AS {column} UNION ALL "
            f"SELECT TIMESTAMP '2015-06-02', '') TO '{local / pattern.format(period='2015')}' (FORMAT parquet)"
        )
        con.execute(
            f"COPY (SELECT TIMESTAMP '2026-11-01' AS din_instante, 7.25::DOUBLE AS {column}) "
            f"TO '{local / pattern.format(period='2026_11')}' (FORMAT parquet)"
        )
        rows = con.execute(
            f"SELECT din_instante::DATE, {column} FROM ({path.replace(folder, f'{local}/')}) ORDER BY 1"
        ).fetchall()
        assert [row[1] for row in rows] == [12.5, None, 7.25]
        assert con.execute(f"SELECT typeof({column}) FROM ({path.replace(folder, f'{local}/')}) LIMIT 1").fetchone() == (
            "DOUBLE",
        )


def test_ons_br_generation_facade_derives_the_period_from_the_file_name(tmp_path: Path) -> None:
    """din_instante has no Parquet statistics upstream, so file_year/file_month are the only pruning columns."""
    _, path = _discovered()["hourly_generation_by_plant"]
    assert "filename = true" in path
    con = duckdb.connect()
    for period in ("2021", "2022_01", "2026_12"):
        con.execute(
            f"COPY (SELECT TIMESTAMP '2000-01-01' AS din_instante, '1' AS val_geracao) "
            f"TO '{tmp_path}/GERACAO_USINA-2_{period}.parquet' (FORMAT parquet)"
        )
    local_sql = path.replace(GENERATION_FOLDER, f"{tmp_path}/")
    rows = con.execute(f"SELECT file_year, file_month FROM ({local_sql}) ORDER BY 1, 2").fetchall()
    assert rows == [(2021, None), (2022, 1), (2026, 12)]
    assert "filename" not in [column[0] for column in con.execute(f"DESCRIBE {local_sql}").fetchall()]


def test_ons_br_load_generation_warns_about_units_and_file_pruning() -> None:
    tables = _tables()
    load_warnings = "\n".join(tables["daily_load_by_subsystem"]["warnings"])
    assert "val_cargaenergiamwmed * 24" in load_warnings
    assert "din_instante::DATE" in load_warnings
    assert "2013-02-02 00:00:01" in load_warnings
    generation_warnings = "\n".join(tables["hourly_generation_by_plant"]["warnings"])
    assert "file_year = <year>" in generation_warnings
    assert "count(DISTINCT id_ons)" in generation_warnings
    assert "odd.aneel.latest.mmgd_installations" in generation_warnings


def test_ons_br_load_generation_validation_pairs_compare_the_same_rows() -> None:
    tables = _tables()
    (load_validation,) = tables["daily_load_by_subsystem"]["validations"]
    assert load_validation["id"] == LOAD_REF
    assert "CARGA_ENERGIA_2025.parquet" in load_validation["direct_sql"]
    assert f"FROM {LOAD_REF}\n" in load_validation["odd_sql"]
    assert load_validation["direct_sql"].split("WHERE")[1] == load_validation["odd_sql"].split("WHERE")[1]

    (generation_validation,) = tables["hourly_generation_by_plant"]["validations"]
    assert generation_validation["id"] == GENERATION_REF
    assert "GERACAO_USINA-2_2026_11.parquet" in generation_validation["direct_sql"]
    assert f"FROM {GENERATION_REF}\n" in generation_validation["odd_sql"]
    # The facade pins the same month file through file_year/file_month; the date range is identical.
    assert "file_year = 2026 AND file_month = 11" in generation_validation["odd_sql"]
    date_range = "din_instante >= TIMESTAMP '2026-11-01' AND din_instante < TIMESTAMP '2026-11-02'"
    assert date_range in generation_validation["direct_sql"]
    assert date_range in generation_validation["odd_sql"]
    assert generation_validation["direct_sql"].split("GROUP BY")[1] == generation_validation["odd_sql"].split("GROUP BY")[1]
