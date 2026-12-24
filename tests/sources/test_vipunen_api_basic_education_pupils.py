from __future__ import annotations

import json
import re
from pathlib import Path

import duckdb

from odd.registry import load_registry

ROW_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "vipunen.api.basic-education-pupils"
NAMESPACE = "odd.vipunen.latest"
TABLE_ID = "basic_education_pupils_by_school"
TABLE_REF = f"{NAMESPACE}.{TABLE_ID}"
DATASET = "perusopetus_oppilaat_lukuvuosi_oppilaitos"
DATA_URL = f"https://api.vipunen.fi/api/resources/{DATASET}/data?limit=100000"
COUNT_URL = f"https://api.vipunen.fi/api/resources/{DATASET}/data/count"
BLOCKED_SOURCE_SQL_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
    "getvariable", "current_setting", "duckdb_settings", "duckdb_secrets",
}
COLUMNS = [
    "lukuvuosi",
    "opetuksenJarjestajanMaakunta",
    "opetuksenJarjestaja",
    "oppilaitos",
    "kooditOpetuksenJarjestajanMaakunta",
    "kooditOpetuksenJarjestaja",
    "kooditOppilaitos",
    "oppilaatLukuvuosiLkm",
    "oppilaatSyyslukukausiLkm",
    "oppilaatKevatlukukausiLkm",
    "tietojoukkoPaivitettyPvm",
]


def _row(lukuvuosi: str, maakunta: tuple[str, str], jarjestaja: tuple[str, str], oppilaitos: tuple[str, str],
         counts: tuple[int, int, int]) -> dict:
    return {
        "lukuvuosi": lukuvuosi,
        "opetuksenJarjestajanMaakunta": maakunta[1],
        "opetuksenJarjestaja": jarjestaja[1],
        "oppilaitos": oppilaitos[1],
        "kooditOpetuksenJarjestajanMaakunta": maakunta[0],
        "kooditOpetuksenJarjestaja": jarjestaja[0],
        "kooditOppilaitos": oppilaitos[0],
        "oppilaatLukuvuosiLkm": counts[0],
        "oppilaatSyyslukukausiLkm": counts[1],
        "oppilaatKevatlukukausiLkm": counts[2],
        "tietojoukkoPaivitettyPvm": "2026-12-03",
    }


UUSIMAA = ("01", "Uusimaa")
HELSINKI = ("0201256-6", "Helsingin kaupunki")
ASKOLA = ("9000162-0", "Askolan kunta")
# Trimmed copies of real API rows (2026-12-22): the five largest Helsinki schools of
# 2024/2025 plus a smaller one, a non-Helsinki provider, a Swedish-named school, the
# in-progress 2026/2027 year (spring count 0), a school with two provider rows in one
# year, and the single row with an empty school code.
FIXTURE = [
    _row("2024/2025", UUSIMAA, HELSINKI, ("03080", "Kannelmäen peruskoulu"), (1280, 1259, 1262)),
    _row("2024/2025", UUSIMAA, HELSINKI, ("03035", "Porolahden peruskoulu"), (1122, 1105, 1108)),
    _row("2024/2025", UUSIMAA, HELSINKI, ("03094", "Pukinmäenkaaren peruskoulu"), (1102, 1088, 1091)),
    _row("2024/2025", UUSIMAA, HELSINKI, ("03100", "Vesalan peruskoulu"), (1071, 1056, 1059)),
    _row("2024/2025", UUSIMAA, HELSINKI, ("03101", "Vuoniityn peruskoulu"), (1019, 1004, 1007)),
    _row("2024/2025", UUSIMAA, HELSINKI, ("03010", "Aleksis Kiven peruskoulu"), (589, 581, 584)),
    _row("2024/2025", UUSIMAA, ASKOLA, ("07253", "Askolan koulu, alakoulu"), (179, 178, 177)),
    _row("2024/2025", UUSIMAA, ("0101263-6", "Espoon kaupunki"), ("03023", "Alberga skola"), (330, 327, 329)),
    _row("2026/2027", UUSIMAA, HELSINKI, ("03080", "Kannelmäen peruskoulu"), (1241, 1241, 0)),
    _row("2020/2021", UUSIMAA, ("0116665-1", "Lauttasaaren yhteiskoulun kannatusyhdistys ry"),
         ("03400", "Lauttasaaren yhteiskoulu"), (472, 470, 470)),
    _row("2020/2021", UUSIMAA, ("3241143-7", "Lauttasaaren yhteiskoulun säätiö sr"),
         ("03400", "Lauttasaaren yhteiskoulu"), (1, 0, 1)),
    _row("2020/2021", ("12", "Pohjois-Karjala"), ("0168900-6", "Kiteen kaupunki"), ("", "Puhoksen päiväkoti"), (1, 1, 0)),
]


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _table() -> dict:
    return _source()["tables"][0]


def _fixture_connection(tmp_path: Path) -> tuple[duckdb.DuckDBPyConnection, str]:
    path = tmp_path / "data.json"
    path.write_text(json.dumps(FIXTURE, ensure_ascii=False), encoding="utf-8")
    return duckdb.connect(), str(path)


def test_vipunen_basic_education_pupils_is_a_keyless_cc_by_rest_json_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["authority"].startswith("Vipunen — opetushallinnon tilastopalvelu")
    assert "Ministry of Education and Culture" in source["authority"]
    assert "Finnish National Agency for Education" in source["authority"]
    assert DATASET in source["authority"]
    assert source["license_url"] == "https://creativecommons.org/licenses/by/4.0/"
    assert source["attribution"].startswith("Vipunen – opetushallinnon tilastopalvelu: perusopetus_oppilaat_lukuvuosi_oppilaitos. Opetushallitus.")
    assert "CC BY 4.0" in source["attribution"]
    assert "Changes:" in source["attribution"]
    assert source["release"]["latest"]["method"] == "static-rest-json-array"
    assert source["release"]["latest"]["url"] == DATA_URL
    assert "resolve_sql" not in source["release"]["latest"]
    assert "auth" not in source
    assert source["discovery"]["namespace"] == NAMESPACE
    assert [table["id"] for table in source["tables"]] == [TABLE_ID]
    for legacy_field in ("duckdb", "description", "homepage", "ai", "tags", "topics", "coverage", "cadence"):
        assert legacy_field not in source


def test_vipunen_basic_education_pupils_table_has_a_matching_validation_pair() -> None:
    table = _table()

    assert table["ref"] == TABLE_REF
    assert table["rows_estimate"] > 0
    assert ROW_DATE.fullmatch(table["rows_as_of"])
    assert table["rows_basis"] == "full"
    assert list(table["columns_hint"]) == COLUMNS
    assert table["description"].startswith("Pupils enrolled in every Finnish basic-education school")
    assert "One row is one school year x one school x one education provider" in table["description"]

    assert len(table["validations"]) == 1
    validation = table["validations"][0]
    assert validation["id"] == TABLE_REF
    assert validation["release"] == "latest"
    assert validation["source_release_floats"] is True
    assert "source_release" not in validation
    assert validation["compare"] == "exact"
    assert validation["order_by"] == ["oppilaatLukuvuosiLkm", "kooditOppilaitos"]
    assert validation["limit"] == 5
    assert f"read_json('{DATA_URL}')" in validation["direct_sql"]
    assert validation["direct_sql"].startswith("INSTALL httpfs; LOAD httpfs;")
    assert f"FROM {TABLE_REF}" in validation["odd_sql"]
    assert "read_json" not in validation["odd_sql"]
    assert "odd." not in validation["direct_sql"]
    for sql_field in ("direct_sql", "odd_sql"):
        sql = validation[sql_field]
        assert "SELECT lukuvuosi, kooditOppilaitos, oppilaitos, opetuksenJarjestaja, oppilaatLukuvuosiLkm" in sql
        assert "WHERE opetuksenJarjestaja = 'Helsingin kaupunki' AND lukuvuosi = '2024/2025'" in sql
        assert "ORDER BY oppilaatLukuvuosiLkm DESC, kooditOppilaitos" in sql
        assert "LIMIT 5" in sql


def test_vipunen_basic_education_pupils_discovery_row_is_a_safe_read_json_facade() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]

    tokens = set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower()))
    assert not tokens & BLOCKED_SOURCE_SQL_TOKENS
    assert discover_sql.count(";") == 1

    rows = duckdb.connect().execute(discover_sql.rstrip().rstrip(";")).fetchall()
    assert rows == [(TABLE_ID, "read_json", DATA_URL)]
    # The limit parameter is deliberate and far above the current row count.
    assert "limit=100000" in DATA_URL


def test_vipunen_basic_education_pupils_fixture_reads_with_expected_types(tmp_path: Path) -> None:
    con, path = _fixture_connection(tmp_path)
    types = {
        name: column_type
        for name, column_type, *_ in con.execute(f"DESCRIBE SELECT * FROM read_json('{path}')").fetchall()
    }

    assert list(types) == COLUMNS
    for code_column in ("kooditOppilaitos", "kooditOpetuksenJarjestaja", "kooditOpetuksenJarjestajanMaakunta", "lukuvuosi"):
        assert types[code_column] == "VARCHAR", code_column
    for count_column in ("oppilaatLukuvuosiLkm", "oppilaatSyyslukukausiLkm", "oppilaatKevatlukukausiLkm"):
        assert types[count_column] == "BIGINT", count_column
    assert types["tietojoukkoPaivitettyPvm"] == "DATE"


def test_vipunen_basic_education_pupils_validation_query_on_fixture(tmp_path: Path) -> None:
    con, path = _fixture_connection(tmp_path)
    direct_sql = _table()["validations"][0]["direct_sql"]
    query = direct_sql.split("\n", 1)[1].replace(DATA_URL, path).rstrip().rstrip(";")

    assert con.execute(query).fetchall() == [
        ("2024/2025", "03080", "Kannelmäen peruskoulu", "Helsingin kaupunki", 1280),
        ("2024/2025", "03035", "Porolahden peruskoulu", "Helsingin kaupunki", 1122),
        ("2024/2025", "03094", "Pukinmäenkaaren peruskoulu", "Helsingin kaupunki", 1102),
        ("2024/2025", "03100", "Vesalan peruskoulu", "Helsingin kaupunki", 1071),
        ("2024/2025", "03101", "Vuoniityn peruskoulu", "Helsingin kaupunki", 1019),
    ]


def test_vipunen_basic_education_pupils_fixture_shows_the_documented_traps(tmp_path: Path) -> None:
    con, path = _fixture_connection(tmp_path)

    # In-progress school year: spring-term count is 0, not NULL, and the year count equals autumn.
    assert con.execute(
        f"""
        SELECT oppilaatKevatlukukausiLkm, oppilaatLukuvuosiLkm = oppilaatSyyslukukausiLkm
        FROM read_json('{path}') WHERE lukuvuosi = '2026/2027'
        """
    ).fetchall() == [(0, True)]
    # Leading zeros in school codes survive as VARCHAR; the one empty code is '' rather than NULL.
    assert con.execute(
        f"SELECT count(*) FILTER (WHERE kooditOppilaitos LIKE '0%'), count(*) FILTER (WHERE kooditOppilaitos = '') FROM read_json('{path}')"
    ).fetchone() == (11, 1)
    # A school with two providers in one year is two rows per (lukuvuosi, kooditOppilaitos).
    assert con.execute(
        f"""
        SELECT kooditOppilaitos, count(*), sum(oppilaatLukuvuosiLkm)
        FROM read_json('{path}') WHERE lukuvuosi = '2020/2021' AND kooditOppilaitos = '03400'
        GROUP BY 1
        """
    ).fetchall() == [("03400", 2, 473)]


def test_vipunen_basic_education_pupils_hints_cover_codes_limit_and_in_progress_year() -> None:
    table = _table()
    warnings = "\n".join(table["warnings"])
    hints = table["columns_hint"]

    assert "limit=100000" in warnings
    assert COUNT_URL in warnings
    assert "2026/2027" in warnings and "in progress" in warnings
    assert "provider's region" in warnings
    assert "Finnish" in warnings and "Swedish" in warnings
    assert "Smoke sample" in warnings and "14,643" in warnings
    assert "5-digit" in hints["kooditOppilaitos"] and "leading zero" in hints["kooditOppilaitos"]
    assert "Y-tunnus" in hints["kooditOpetuksenJarjestaja"]
    assert "2-digit" in hints["kooditOpetuksenJarjestajanMaakunta"]
    assert "0" in hints["oppilaatKevatlukukausiLkm"] and "in-progress" in hints["oppilaatKevatlukukausiLkm"]
    assert "refreshed" in hints["tietojoukkoPaivitettyPvm"]
    assert "school year" in table["ask_for"][0]


def test_vipunen_basic_education_pupils_list_items_are_strings() -> None:
    table = _table()

    for field in ("ask_for", "warnings"):
        assert table[field], field
        for item in table[field]:
            assert isinstance(item, str), (field, item)
