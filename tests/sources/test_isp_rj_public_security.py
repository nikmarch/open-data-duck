from __future__ import annotations

import json
from pathlib import Path

import duckdb

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "isp_rj.public_security"
NAMESPACE = "odd.isp_rj.latest"
FILE_BASE = "https://www.ispdados.rj.gov.br/Arquivos/"
FILES = {
    "occurrences_by_police_station_monthly": "BaseDPEvolucaoMensalCisp.csv",
    "occurrences_by_municipality_monthly": "BaseMunicipioMensal.csv",
}
KEY_COLUMNS = {
    "occurrences_by_police_station_monthly": ["cisp", "mes", "ano", "mes_ano", "aisp", "risp", "munic", "mcirc", "regiao"],
    "occurrences_by_municipality_monthly": ["fmun_cod", "fmun", "ano", "mes", "mes_ano", "regiao"],
}
TEXT_COLUMNS = {"mes_ano", "munic", "fmun", "regiao"}


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _tables() -> dict[str, dict]:
    return {table["id"]: table for table in _source()["tables"]}


def _discovery_rows() -> dict[str, tuple]:
    discover_sql = _source()["discovery"]["discover_sql"]
    rows = duckdb.connect().execute(discover_sql.rstrip().rstrip(";")).fetchall()
    return {row[0]: row[1:] for row in rows}


def test_isp_rj_declares_keyless_public_domain_state_source() -> None:
    source = _source()
    assert source["status"] == "candidate"
    assert source["categories"] == ["crime-justice"]
    assert source["geography"] == [{"level": "state", "code": "BR-RJ"}]
    assert source["license_url"] == "https://dadosabertos.rj.gov.br/dataset/isp-estatisticas-de-seguranca-publica"
    assert "ODC-PDDL" in source["attribution"]
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["discovery"]["namespace"] == NAMESPACE


def test_isp_rj_discovery_pins_delimiter_encoding_and_types() -> None:
    # The validator rejects a semicolon inside source SQL, so it is built with chr(59).
    assert ";" not in _source()["discovery"]["discover_sql"].rstrip().rstrip(";")
    rows = _discovery_rows()
    tables = _tables()
    assert list(rows) == list(FILES) == list(tables)
    indicators = {}
    for table_id, (reader, path, layer, reader_options) in rows.items():
        assert (reader, path, layer) == ("read_csv", FILE_BASE + FILES[table_id], None)
        options = json.loads(reader_options)
        columns = options.pop("columns")
        assert options == {"header": True, "delim": ";", "quote": '"', "encoding": "latin-1"}
        assert list(columns) == list(tables[table_id]["columns_hint"])
        keys = KEY_COLUMNS[table_id]
        assert list(columns)[: len(keys)] == keys
        # Feminicide is blank until 2024-10, so sniffing would make it VARCHAR.
        assert {name for name, kind in columns.items() if kind == "VARCHAR"} == TEXT_COLUMNS & set(keys)
        assert set(columns.values()) == {"VARCHAR", "BIGINT"}
        indicators[table_id] = list(columns)[len(keys) :]
    police, municipal = indicators.values()
    assert police == municipal
    assert len(police) == 56  # 55 indicators and fase


def test_isp_rj_validation_pairs_run_the_same_query() -> None:
    rows = _discovery_rows()
    for table_id, table in _tables().items():
        ref = f"{NAMESPACE}.{table_id}"
        assert table["ref"] == ref
        [validation] = table["validations"]
        assert validation["id"] == ref
        assert validation["compare"] == "exact"
        direct_sql, odd_sql = validation["direct_sql"], validation["odd_sql"]
        assert f"'{FILE_BASE}{FILES[table_id]}'" in direct_sql
        for column, kind in json.loads(rows[table_id][3])["columns"].items():
            assert f"'{column}': '{kind}'" in direct_sql
        assert "ano = 2023" in odd_sql  # a closed year, outside the revision window
        assert direct_sql.split("\n)\n", 1)[1] == odd_sql.split(f"FROM {ref}\n", 1)[1]
        assert direct_sql.split("LOAD httpfs;\n", 1)[1].split("\nFROM ", 1)[0] in odd_sql


def test_isp_rj_warns_about_series_breaks_and_totals() -> None:
    tables = _tables()
    for table in tables.values():
        warnings = "\n".join(table["warnings"])
        assert "never sum across all indicator columns" in warnings
        assert "until September 2024 feminicide" in warnings
        assert "coalesce(feminicidio, 0)" in warnings
        assert "fase = 2" in warnings
        assert "sinesp.vde" in warnings
        assert all(isinstance(item, str) for item in table["warnings"] + table["ask_for"])
    police = "\n".join(tables["occurrences_by_police_station_monthly"]["warnings"])
    assert "mcirc starting with 99999" in police
    assert "Station areas change over time" in police
