from __future__ import annotations

import json
import re
from datetime import datetime
from pathlib import Path

import duckdb
import pytest

from odd.registry import load_registry
from odd.source_sql_policy import check_source_sql


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "stortinget.open-data.representatives"
NAMESPACE = "odd.stortinget.latest"
SESJONER_URL = "https://data.stortinget.no/eksport/sesjoner?format=json"
REPRESENTANTER_PREFIX = "https://data.stortinget.no/eksport/representanter?stortingsperiodeid="
SAKER_PREFIX = "https://data.stortinget.no/eksport/saker?sesjonid="
PINNED_VARIABLE = "stortinget_release"
BLOCKED_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
    "getvariable", "current_setting", "duckdb_settings", "duckdb_secrets",
}
REPRESENTATIVE_COLUMNS = [
    "id", "fornavn", "etternavn", "kjoenn", "foedselsdato", "doedsdato", "fylke_id", "fylke", "historisk_fylke",
    "parti_id", "parti", "stortingsperiode_id",
]
CASE_COLUMNS = [
    "id", "sak_fremmet_id", "sesjon_id", "behandlet_sesjon_id", "type", "status", "dokumentgruppe", "innstilling_id",
    "innstilling_kode", "komite_id", "komite", "korttittel", "tittel", "henvisning", "sist_oppdatert_dato", "emner",
    "hovedemner", "forslagstillere", "saksordfoerere",
]


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _tables() -> dict[str, dict]:
    return {table["id"]: table for table in _source()["tables"]}


def _tokens(sql: str) -> set[str]:
    return set(re.findall(r"[A-Za-z0-9_]+", sql.lower()))


def _discovery_rows(release: str) -> dict[str, str]:
    """Table name -> source-controlled table SQL for one release, without any network."""
    discover_sql = _source()["discovery"]["discover_sql"].replace("{release}", release).strip().rstrip(";")
    rows = duckdb.connect().execute(discover_sql).fetchall()
    assert [(row[0], row[1]) for row in rows] == [("representatives", "sql"), ("cases", "sql")]
    return {row[0]: row[2] for row in rows}


def _url(table_sql: str) -> str:
    match = re.search(r"read_json\('([^']*)'", table_sql)
    assert match is not None
    return match.group(1)


def _ms_date(day: str, offset: str = "+0100") -> str:
    """The API's Microsoft JSON date: local midnight as epoch milliseconds plus the UTC offset."""
    local_midnight = datetime.fromisoformat(f"{day}T00:00:00+00:00")
    ms = int(local_midnight.timestamp() * 1000) - int(offset[:3]) * 3_600_000
    return f"/Date({ms}{offset})/"


def _representant(iid: str, first: str, last: str, sex: int, born: str, died: str | None, fylke: tuple, parti: tuple) -> dict:
    return {
        "respons_dato_tid": "/Date(1798280724169+0100)/", "versjon": "1.6",
        "doedsdato": died, "etternavn": last, "foedselsdato": born, "fornavn": first, "id": iid, "kjoenn": sex,
        "fylke": {"respons_dato_tid": "/Date(1798252604269+0100)/", "versjon": "1.6",
                  "historisk_fylke": fylke[2], "id": fylke[0], "navn": fylke[1]},
        "parti": {"respons_dato_tid": "/Date(1798243219930+0100)/", "versjon": "1.6",
                  "id": parti[0], "navn": parti[1], "representert_parti": True},
        "vara_representant": False,
    }


def _representanter_file(path: Path) -> None:
    """A miniature representanter export with the real nesting and /Date()/ strings."""
    path.write_text(json.dumps({
        "respons_dato_tid": "/Date(1798280724169+0100)/", "versjon": "1.6",
        "representanter_liste": [
            _representant("BJMO", "Bjørnar", "Moxnes", 2, _ms_date("1981-12-19"), None, ("Os", "Oslo", False), ("R", "Rødt")),
            _representant("AGNVIL", "Agnes Nærland", "Viljugrein", 1, _ms_date("1997-01-18"), None, ("Os", "Oslo", False), ("A", "Arbeiderpartiet")),
            _representant("ALKJ", "Alv", "Kjøs", 2, _ms_date("1894-06-04", "+0200"), _ms_date("1990-04-14", "+0200"), ("He", "Hedmark", True), ("H", "Høyre")),
        ],
    }), encoding="utf-8")


def _sak(sid: int, *, type_: int, status: int, gruppe: int, kode: int, innstilling: int, komite: tuple | None, behandlet: str | None) -> dict:
    person = {"respons_dato_tid": "/Date(1)/", "versjon": "1.6", "doedsdato": None, "etternavn": "Raja",
              "foedselsdato": "/Date(184374000000+0100)/", "fornavn": "Abid", "id": "ABIR", "kjoenn": 2,
              "fylke": {"historisk_fylke": False, "id": "Ak", "navn": "Akershus"},
              "parti": {"id": "V", "navn": "Venstre", "representert_parti": True}, "vara_representant": False}
    return {
        "respons_dato_tid": "/Date(1)/", "versjon": "1.6", "behandlet_sesjon_id": behandlet, "dokumentgruppe": gruppe,
        "emne_liste": [
            {"er_hovedemne": True, "hovedemne_id": 45, "id": 45, "navn": "Forskning", "underemne_liste": []},
            {"er_hovedemne": False, "hovedemne_id": 187, "id": 57, "navn": "Skattefradrag", "underemne_liste": []},
        ],
        "forslagstiller_liste": [person], "henvisning": "Dokument 12:1 (2022-2023)", "id": sid,
        "innstilling_id": innstilling, "innstilling_kode": kode,
        "komite": None if komite is None else {"respons_dato_tid": "/Date(1)/", "versjon": "1.6", "id": komite[0], "navn": komite[1]},
        "korttittel": f"Sak {sid}", "sak_fremmet_id": sid, "saksordfoerer_liste": [],
        "sist_oppdatert_dato": _ms_date("2025-10-21", "+0200"), "status": status,
        "tittel": f"Full tittel {sid}", "type": type_,
    }


def _saker_file(path: Path, *, empty: bool = False) -> None:
    """A miniature saker export; empty=True is the real shape of a future session."""
    saker = [] if empty else [
        _sak(93233, type_=2, status=2, gruppe=5, kode=0, innstilling=-1, komite=("KONTROLL", "Kontroll- og konstitusjonskomiteen"), behandlet=None),
        _sak(200309, type_=1, status=1, gruppe=4, kode=1, innstilling=17561, komite=("FINANS", "Finanskomiteen"), behandlet="2026-2027"),
        _sak(200400, type_=3, status=6, gruppe=1, kode=2, innstilling=17600, komite=None, behandlet="2025-2026"),
        _sak(200500, type_=9, status=7, gruppe=12, kode=3, innstilling=1, komite=None, behandlet=None),
    ]
    path.write_text(json.dumps({"respons_dato_tid": "/Date(1)/", "versjon": "1.6", "saker_liste": saker, "sesjon_id": "2025-2026"}), encoding="utf-8")


def test_stortinget_is_an_attributed_keyless_json_api_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["categories"] == ["elections"]
    assert source["geography"] == [{"level": "country", "code": "NO"}]
    assert source["license_url"] == "https://data.stortinget.no/om-datatjenesten/bruksvilkar/"
    assert "Kilde: Stortinget" in source["attribution"]
    assert "NLOD" in source["attribution"]
    assert "https://data.norge.no/nlod/en/2.0" in source["attribution"]
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["discovery"]["namespace"] == NAMESPACE
    assert [table["id"] for table in source["tables"]] == ["representatives", "cases"]
    for legacy_field in ("duckdb", "description", "homepage", "ai", "tags", "topics"):
        assert legacy_field not in source


def test_stortinget_release_is_the_current_session() -> None:
    release = _source()["release"]

    assert release["latest"]["url"] == SESJONER_URL
    assert SESJONER_URL in release["latest"]["resolve_sql"]
    assert "innevaerende_sesjon.id" in release["latest"]["resolve_sql"]
    assert release["pinned"] == {"duckdb_setting": PINNED_VARIABLE, "example": "2025-2026"}
    assert not _tokens(release["latest"]["resolve_sql"]) & BLOCKED_TOKENS
    assert check_source_sql(SOURCE_ID, release["latest"]["resolve_sql"]) is True


def test_stortinget_tables_hint_every_facade_column_and_the_join_key() -> None:
    tables = _tables()

    assert list(tables["representatives"]["columns_hint"]) == REPRESENTATIVE_COLUMNS
    assert list(tables["cases"]["columns_hint"]) == CASE_COLUMNS
    assert tables["representatives"]["key_columns"] == ["id", "parti_id", "fylke"]
    assert tables["cases"]["key_columns"] == ["id", "komite_id", "dokumentgruppe"]
    for table in tables.values():
        assert table["rows_basis"] == "full"
        assert isinstance(table["rows_estimate"], int) and table["rows_estimate"] > 0
        assert re.fullmatch(r"\d{4}-\d{2}-\d{2}", table["rows_as_of"])
        assert any("ssb.statbank.storting" in warning for warning in table["warnings"])
        assert any(PINNED_VARIABLE in item for item in table["ask_for"])
        assert any("100" in warning and "429" in warning for warning in table["warnings"])
    assert "join key to cases.forslagstillere[].id" in tables["representatives"]["columns_hint"]["id"]
    assert "joins representatives.id" in tables["cases"]["columns_hint"]["forslagstillere"]
    assert "voteringer?sakid=" in tables["cases"]["columns_hint"]["id"]

    representatives_warnings = "\n".join(tables["representatives"]["warnings"])
    assert f"SET VARIABLE {PINNED_VARIABLE} = '2024-2025'" in representatives_warnings
    assert "stortingsperiodeid=1945-49" in representatives_warnings
    cases_warnings = "\n".join(tables["cases"]["warnings"])
    assert "HTTP 400" in cases_warnings
    assert "voteringsresultat?voteringid=" in cases_warnings


def test_stortinget_validation_pairs_read_the_same_endpoints_as_the_facade() -> None:
    tables = _tables()

    representatives = tables["representatives"]["validations"][0]
    assert representatives["id"] == tables["representatives"]["ref"] == f"{NAMESPACE}.representatives"
    assert representatives["release"] == "latest"
    assert representatives["source_release"] == "2025-2026"
    assert representatives["compare"] == "exact"
    assert representatives["order_by"] == ["id"]
    assert representatives["limit"] == 5
    assert f"read_json('{REPRESENTANTER_PREFIX}2025-2029&format=json')" in representatives["direct_sql"]
    assert f"SET VARIABLE {PINNED_VARIABLE} = '2025-2026';" in representatives["odd_sql"]
    assert f"FROM {NAMESPACE}.representatives" in representatives["odd_sql"]
    assert "WHERE fylke = 'Oslo'" in representatives["odd_sql"]
    assert "read_json" not in representatives["odd_sql"]

    cases = tables["cases"]["validations"][0]
    assert cases["id"] == tables["cases"]["ref"] == f"{NAMESPACE}.cases"
    assert cases["release"] == "latest"
    assert cases["source_release"] == "2025-2026"
    assert cases["compare"] == "exact"
    assert cases["order_by"] == ["id"]
    assert cases["limit"] == 5
    assert f"read_json('{SAKER_PREFIX}2025-2026&format=json')" in cases["direct_sql"]
    assert "WHERE s.dokumentgruppe = 5" in cases["direct_sql"]
    assert f"SET VARIABLE {PINNED_VARIABLE} = '2025-2026';" in cases["odd_sql"]
    assert f"FROM {NAMESPACE}.cases" in cases["odd_sql"]
    assert "WHERE dokumentgruppe = 'grunnlovsforslag'" in cases["odd_sql"]
    assert "read_json" not in cases["odd_sql"]


@pytest.mark.parametrize(
    ("release", "period"),
    [
        ("2025-2026", "2025-2029"),
        ("2026-2027", "2025-2029"),
        ("2028-2029", "2025-2029"),
        ("2024-2025", "2021-2025"),
        ("2005-2006", "2005-2009"),
        ("2001-2002", "2001-2005"),
        ("2000-2001", "1997-2001"),
        ("1997-98", "1997-2001"),
        ("1996-97", "1993-97"),
        ("1993-94", "1993-97"),
        ("1989-90", "1989-93"),
        ("1986-87", "1985-89"),
    ],
)
def test_stortinget_discovery_derives_the_period_from_the_session(release: str, period: str) -> None:
    tables = _discovery_rows(release)

    assert _url(tables["representatives"]) == f"{REPRESENTANTER_PREFIX}{period}&format=json"
    assert f"'{period}' AS stortingsperiode_id" in tables["representatives"]
    assert _url(tables["cases"]) == f"{SAKER_PREFIX}{release}&format=json"
    assert f"'{release}' AS sesjon_id" in tables["cases"]
    for table_sql in tables.values():
        assert not _tokens(table_sql) & BLOCKED_TOKENS
        assert check_source_sql(SOURCE_ID, table_sql) is True


def test_stortinget_discovery_is_one_statement_without_blocked_tokens() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]
    assert discover_sql.count(";") == 1
    # The native source-SQL validator tokenizes on non-alphanumerics, ignoring string literals.
    assert not _tokens(discover_sql) & BLOCKED_TOKENS


@pytest.mark.parametrize("release", ["2025", "latest", "2025-2026;DROP", "2025/2026", "abcd-efgh"])
def test_stortinget_discovery_refuses_a_release_that_is_not_a_session(release: str) -> None:
    with pytest.raises(duckdb.Error, match="release must be a session id"):
        _discovery_rows(release)


def test_stortinget_discovery_refuses_sessions_before_the_api_starts() -> None:
    with pytest.raises(duckdb.Error, match="sessions start at 1986-87"):
        _discovery_rows("1984-85")


def test_stortinget_representatives_sql_flattens_the_export_offline(tmp_path: Path) -> None:
    representanter = tmp_path / "representanter.json"
    _representanter_file(representanter)
    table_sql = _discovery_rows("2025-2026")["representatives"]
    url = _url(table_sql)
    assert table_sql.count(url) == 1
    offline_sql = table_sql.replace(url, str(representanter))

    con = duckdb.connect()
    columns = con.execute(f"DESCRIBE {offline_sql}").fetchall()
    assert [column[0] for column in columns] == REPRESENTATIVE_COLUMNS
    types = dict((column[0], column[1]) for column in columns)
    assert types["kjoenn"] == "VARCHAR"
    assert types["foedselsdato"] == "DATE"
    assert types["doedsdato"] == "DATE"
    assert types["historisk_fylke"] == "BOOLEAN"

    rows = con.execute(
        f"SELECT id, fornavn, etternavn, kjoenn, foedselsdato, doedsdato, fylke_id, fylke, historisk_fylke, parti_id, parti, stortingsperiode_id "
        f"FROM ({offline_sql}) ORDER BY id"
    ).fetchall()
    assert [tuple(str(value) for value in row) for row in rows] == [
        ("AGNVIL", "Agnes Nærland", "Viljugrein", "kvinne", "1997-01-18", "None", "Os", "Oslo", "False", "A", "Arbeiderpartiet", "2025-2029"),
        ("ALKJ", "Alv", "Kjøs", "mann", "1894-06-04", "1990-04-14", "He", "Hedmark", "True", "H", "Høyre", "2025-2029"),
        ("BJMO", "Bjørnar", "Moxnes", "mann", "1981-12-19", "None", "Os", "Oslo", "False", "R", "Rødt", "2025-2029"),
    ]
    # The validation pair's Oslo filter and ordering work on the flattened columns.
    assert con.execute(
        f"SELECT id, fylke, parti_id FROM ({offline_sql}) WHERE fylke = 'Oslo' ORDER BY id LIMIT 5"
    ).fetchall() == [("AGNVIL", "Oslo", "A"), ("BJMO", "Oslo", "R")]


def test_stortinget_cases_sql_labels_the_codes_offline(tmp_path: Path) -> None:
    table_sql = _discovery_rows("2025-2026")["cases"]
    url = _url(table_sql)
    assert table_sql.count(url) == 1
    con = duckdb.connect()

    saker = tmp_path / "saker.json"
    _saker_file(saker)
    offline_sql = table_sql.replace(url, str(saker))
    columns = con.execute(f"DESCRIBE {offline_sql}").fetchall()
    assert [column[0] for column in columns] == CASE_COLUMNS
    types = dict((column[0], column[1]) for column in columns)
    assert types["id"] == "BIGINT"
    assert types["innstilling_id"] == "BIGINT"
    assert types["sist_oppdatert_dato"] == "DATE"
    assert types["emner"] == "VARCHAR[]"
    assert types["forslagstillere"] == "STRUCT(id VARCHAR, navn VARCHAR, parti_id VARCHAR)[]"

    rows = con.execute(
        f"SELECT id, sesjon_id, behandlet_sesjon_id, type, status, dokumentgruppe, innstilling_id, innstilling_kode, komite_id, komite "
        f"FROM ({offline_sql}) ORDER BY id"
    ).fetchall()
    assert rows == [
        (93233, "2025-2026", None, "alminneligsak", "til_behandling", "grunnlovsforslag", None, None, "KONTROLL", "Kontroll- og konstitusjonskomiteen"),
        (200309, "2025-2026", "2026-2027", "budsjett", "behandlet", "representantforslag", 17561, "innstilling_s", "FINANS", "Finanskomiteen"),
        (200400, "2025-2026", "2025-2026", "lovsak", "bortfalt", "proposisjon", 17600, "innstilling_l", None, None),
        # Codes outside the documented lists are kept as their number instead of becoming NULL.
        (200500, "2025-2026", None, "9", "7", "12", 1, None, None, None),
    ]
    detail = con.execute(
        f"SELECT korttittel, tittel, henvisning, sist_oppdatert_dato, emner, hovedemner, forslagstillere, saksordfoerere "
        f"FROM ({offline_sql}) WHERE id = 93233"
    ).fetchone()
    assert detail is not None
    assert detail[:3] == ("Sak 93233", "Full tittel 93233", "Dokument 12:1 (2022-2023)")
    assert str(detail[3]) == "2025-10-21"
    assert detail[4] == ["Forskning", "Skattefradrag"]
    assert detail[5] == ["Forskning"]
    assert detail[6] == [{"id": "ABIR", "navn": "Abid Raja", "parti_id": "V"}]
    assert detail[7] == []
    assert con.execute(
        f"SELECT id FROM ({offline_sql}) WHERE dokumentgruppe = 'grunnlovsforslag' ORDER BY id LIMIT 5"
    ).fetchall() == [(93233,)]

    # A future session answers an empty saker_liste: zero rows, not an error.
    empty = tmp_path / "future.json"
    _saker_file(empty, empty=True)
    assert con.execute(f"SELECT count(*) FROM ({table_sql.replace(url, str(empty))})").fetchall() == [(0,)]
