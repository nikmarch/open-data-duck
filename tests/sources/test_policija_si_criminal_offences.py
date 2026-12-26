from __future__ import annotations

import re
from datetime import date
from pathlib import Path

import duckdb

from odd.registry import load_registry
from odd.source_coverage import classify_source, load_plan

ROW_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "policija_si.criminal_offences"
NAMESPACE = "odd.policija_si.latest"
TABLE_ID = "criminal_offence_persons"
TABLE_REF = f"{NAMESPACE}.{TABLE_ID}"
ZIP_BASE = "https://www.policija.si/baza/kd"
FILE_YEARS = list(range(2009, 2026))
# The 33 source headers of kd2010.csv onward (kd2009.csv names four of them differently).
SOURCE_HEADERS = [
    "ZaporednaStevilkaKD", "MesecStoritve", "UraStoritve", "DanVTednu", "PUStoritveKD", "Povratnik", "OpisKD",
    "PoglavjeKD", "GospodarskiKriminal", "OrganiziranKriminal", "MladoletniskaKriminaliteta", "Poskus",
    "KriminalisticnaOznacba1", "KriminalisticnaOznacba2", "KriminalisticnaOznacba3", "UporabljenoSredstvo1",
    "UporabljenoSredstvo2", "UporabljenoSredstvo3", "UporabljenoSredstvo4", "UpravnaEnotaStoritve", "OpisKraja",
    "LetoZakljucnegaDokumenta", "VrstaZakljucnegaDokumenta", "ZaporednaStevilkaOsebeVKD", "VrstaOsebe",
    "StarostniRazred", "Spol", "Drzavljanstvo", "Poskodba", "VplivAlkohola", "VplivMamil", "OrganiziranaZdruzba",
    "Skoda",
]
HEADERS_2009 = [
    h.replace("MesecStoritve", "DatumStoritve")
    .replace("PUStoritveKD", "OrganizacijskaEnotaStoritve")
    .replace("UpravnaEnotaStoritve", "UpravnaEnota")
    .replace("VrstaZakljucnegaDokumenta", "VrstaZakDokumenta")
    for h in SOURCE_HEADERS
]
COLUMNS = [
    "file_year", "offence_id", "person_id", "commission_month", "hour", "hour_band", "weekday", "weekday_iso",
    "police_directorate", "repeat_offender", "criminal_code", "offence_code", "offence_article", "offence_name",
    "chapter", "economic_crime", "organised_crime", "juvenile_crime", "attempt", "crime_marker_1", "crime_marker_2",
    "crime_marker_3", "means_1", "means_2", "means_3", "means_4", "administrative_unit", "scene", "closing_document",
    "person_role", "age_class", "sex", "citizenship", "injury", "alcohol_influence", "drug_influence",
    "organised_group", "damage_class",
]
COLUMN_TYPES = {
    "file_year": "INTEGER", "commission_month": "DATE", "hour": "INTEGER", "weekday_iso": "INTEGER",
    "offence_article": "INTEGER", "repeat_offender": "BOOLEAN", "economic_crime": "BOOLEAN",
    "organised_crime": "BOOLEAN", "juvenile_crime": "BOOLEAN", "attempt": "BOOLEAN", "organised_group": "BOOLEAN",
}
BLOCKED_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
    "getvariable", "current_setting", "duckdb_settings", "duckdb_secrets",
}


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _table() -> dict:
    [table] = _source()["tables"]
    return table


def _discovery_row() -> tuple:
    discover_sql = _source()["discovery"]["discover_sql"]
    [row] = duckdb.connect().execute(discover_sql.rstrip().rstrip(";")).fetchall()
    return row


def _local_facade_sql(files: dict[int, Path]) -> str:
    """Rewrite the discovery path so the zip:// member list reads local CSV files instead."""
    path = _discovery_row()[2]
    remote_list = (
        "list_transform([" + ", ".join(str(y) for y in FILE_YEARS) + "], "
        "lambda y: 'zip://https://www.policija.si/baza/kd' || y || '.zip/kd' || y || '.csv')"
    )
    assert remote_list in path
    local_list = "[" + ", ".join(f"'{files[year]}'" for year in sorted(files)) + "]"
    path = path.replace(remote_list, local_list)
    assert "policija.si" not in path
    return path


def _write_csv(path: Path, headers: list[str], rows: list[list[str | None]]) -> None:
    lines = [";".join(headers)]
    for row in rows:
        assert len(row) == len(headers)
        lines.append(";".join("" if value is None else value for value in row))
    path.write_bytes(("\r\n".join(lines) + "\r\n").encode("windows-1250"))


def _row(**overrides: str | None) -> list[str | None]:
    base = {
        "ZaporednaStevilkaKD": "000001", "MesecStoritve": "06.2025", "UraStoritve": "15:00-15:59",
        "DanVTednu": "SREDA", "PUStoritveKD": "PU LJUBLJANA", "Povratnik": "NE",
        "OpisKD": "KZ12/204*/2/S/ - TATVINA", "PoglavjeKD": "KD ZOPER PREMOŽENJE",
        "GospodarskiKriminal": "SPLOŠNA", "OrganiziranKriminal": " ", "MladoletniskaKriminaliteta": " ",
        "Poskus": "NE", "KriminalisticnaOznacba1": "PREGON NA PREDLOG - O", "KriminalisticnaOznacba2": None,
        "KriminalisticnaOznacba3": None, "UporabljenoSredstvo1": "048-DENAR", "UporabljenoSredstvo2": None,
        "UporabljenoSredstvo3": None, "UporabljenoSredstvo4": None, "UpravnaEnotaStoritve": "LJUBLJANA",
        "OpisKraja": "PRODAJNI PROSTOR", "LetoZakljucnegaDokumenta": "2025", "VrstaZakljucnegaDokumenta": "OVADBA",
        "ZaporednaStevilkaOsebeVKD": "000001001", "VrstaOsebe": "ŽRTEV", "StarostniRazred": "34-44",
        "Spol": "ŽENSKI", "Drzavljanstvo": "SLOVENSKO", "Poskodba": "BREZ POŠKODBE", "VplivAlkohola": "NN",
        "VplivMamil": "NN", "OrganiziranaZdruzba": "NE", "Skoda": "100 - 1.000 EUR",
    }
    unknown = set(overrides) - set(base)
    assert not unknown, unknown
    base.update(overrides)
    return [base[h] for h in SOURCE_HEADERS]


def test_policija_si_is_a_keyless_cc_by_zip_csv_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["categories"] == ["crime-justice"]
    assert source["geography"] == [{"level": "country", "code": "SI"}]
    assert source["authority"].startswith("Policija (Slovenian Police)")
    assert "Ministry of the Interior" in source["authority"]
    assert "podatki.gov.si" in source["authority"]
    assert source["license_url"] == "https://podatki.gov.si/dataset/mnzpkazniva-dejanja-od-leta-2009-dalje"
    assert source["attribution"].startswith("Source: Policija (Slovenian Police) — Kazniva dejanja od leta 2009 dalje, podatki.gov.si, CC BY 4.0")
    assert "https://creativecommons.org/licenses/by/4.0/" in source["attribution"]
    assert "Changes:" in source["attribution"]
    assert source["requirements"] == {
        "duckdb_extensions": ["httpfs", {"name": "zipfs", "repository": "community"}, "encodings"]
    }
    assert source["release"]["latest"]["method"] == "static-zip-member"
    assert source["release"]["latest"]["url"] == source["license_url"]
    assert source["discovery"]["namespace"] == NAMESPACE
    assert [table["id"] for table in source["tables"]] == [TABLE_ID]
    for legacy_field in ("duckdb", "description", "homepage", "ai", "tags", "topics"):
        assert legacy_field not in source


def test_policija_si_is_classified_as_developed_national_crime_justice() -> None:
    plan = load_plan(Path("docs/source-coverage.yml"))
    assert classify_source(SOURCE_ID, _source()["categories"], plan.classify) == ("crime-justice", "developed-national")


def test_policija_si_does_not_collide_with_the_other_slovenian_source() -> None:
    registry = load_registry(REGISTRY_PATH)
    siblings = [source for source in registry["sources"] if source["id"] != SOURCE_ID and any(g.get("code") == "SI" for g in source["geography"])]

    assert {source["id"] for source in siblings} >= {"surs.sistat.trade"}
    for sibling in siblings:
        assert sibling["discovery"]["namespace"] != NAMESPACE
        assert TABLE_REF not in {table["ref"] for table in sibling["tables"]}


def test_policija_si_table_is_table_first() -> None:
    table = _table()

    assert table["ref"] == TABLE_REF
    assert list(table["columns_hint"]) == COLUMNS
    assert table["rows_basis"] == "full"
    assert ROW_DATE.fullmatch(table["rows_as_of"])
    assert table["rows_estimate"] > 2_000_000
    assert any("file_year" in item for item in table["ask_for"])
    warnings = "\n".join(table["warnings"])
    assert "Smoke sample on 2026-12-26" in warnings
    assert "Reader:" in warnings
    assert "chr(59)" in warnings
    assert "windows-1250" in warnings
    assert "Overlap:" in warnings
    assert "eurostat.crime" in warnings
    assert "count(DISTINCT offence_id)" in warnings
    assert "closing document" in warnings
    assert "Always filter on file_year" in warnings
    assert "kd2008.zip" in warnings
    assert "zipfs availability" in warnings


def test_policija_si_validation_pair_matches() -> None:
    [validation] = _table()["validations"]

    assert validation["id"] == TABLE_REF
    assert validation["release"] == "latest"
    assert validation["source_release_floats"] is True
    assert validation["compare"] == "exact"
    assert validation["order_by"] == ["police_directorate"]
    assert validation["limit"] == 10
    direct_sql, odd_sql = validation["direct_sql"], validation["odd_sql"]
    assert direct_sql.startswith("INSTALL httpfs; LOAD httpfs;\nINSTALL zipfs FROM community; LOAD zipfs;\nINSTALL encodings; LOAD encodings;\n")
    assert f"'zip://{ZIP_BASE}2025.zip/kd2025.csv'" in direct_sql
    assert "delim = ';', header = true, encoding = 'windows-1250', all_varchar = true" in direct_sql
    assert "count(DISTINCT ZaporednaStevilkaKD) AS offences" in direct_sql
    assert f"FROM {TABLE_REF}\n" in odd_sql
    assert "WHERE file_year = 2025 AND" in odd_sql
    assert "count(DISTINCT offence_id) AS offences" in odd_sql
    for sql in (direct_sql, odd_sql):
        assert "read_csv" in sql or sql is odd_sql
        assert "police_directorate IN ('PU LJUBLJANA', 'PU MARIBOR', 'PU CELJE')" in sql.replace("PUStoritveKD IN", "police_directorate IN")
        assert sql.rstrip().endswith("GROUP BY police_directorate\nORDER BY police_directorate\nLIMIT 10;")
    assert "read_csv" not in odd_sql
    assert "zipfs" not in odd_sql
    assert "encodings" not in odd_sql


def test_policija_si_discovery_is_safe_source_controlled_sql() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]

    assert not set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower())) & BLOCKED_TOKENS
    # Native validation rejects any semicolon, so the CSV delimiter is chr(59).
    assert discover_sql.count(";") == 1
    assert "chr(59)" in discover_sql
    assert "';'" not in discover_sql

    name, reader, path = _discovery_row()
    assert (name, reader) == (TABLE_ID, "sql")
    assert ";" not in path
    assert not set(re.findall(r"[A-Za-z0-9_]+", path.lower())) & BLOCKED_TOKENS
    # Every year 2009-2025 is in the literal list and the lambda builds the member URL on policija.si.
    assert "list_transform([" + ", ".join(str(y) for y in FILE_YEARS) + "]" in path
    assert "lambda y: 'zip://https://www.policija.si/baza/kd' || y || '.zip/kd' || y || '.csv'" in path
    assert "delim = chr(59), header = true, encoding = 'windows-1250', filename = true, columns = {" in path
    for header in SOURCE_HEADERS:
        assert f"'{header}': 'VARCHAR'" in path, header
    for column in COLUMNS:
        assert f" AS {column}" in path, column
    assert "LetoZakljucnegaDokumenta AS" not in path


def test_policija_si_facade_renames_types_and_derives_columns(tmp_path: Path) -> None:
    kd2025 = tmp_path / "kd2025.csv"
    _write_csv(
        kd2025,
        SOURCE_HEADERS,
        [
            _row(),
            _row(
                ZaporednaStevilkaOsebeVKD="000001002", VrstaOsebe="OVADENI OSUMLJENEC", StarostniRazred="18-24",
                Spol="MOŠKI", Drzavljanstvo="TUJE", Poskodba=None, VplivAlkohola="DA", VplivMamil="NE",
                OrganiziranaZdruzba="DA", Povratnik="DA",
            ),
            _row(
                ZaporednaStevilkaKD="000002", MesecStoritve="12.1999", UraStoritve="00:00-00:59", DanVTednu="NEDELJA",
                PUStoritveKD="PU MARIBOR", OpisKD="KZ12/205*/1/1 S/ - VELIKA TATVINA", GospodarskiKriminal="GOSPODARSKA",
                OrganiziranKriminal="ORGANIZIRANA", MladoletniskaKriminaliteta="MLADOLETNIŠKA", Poskus="DA",
                KriminalisticnaOznacba1="Z VLOMOM- O", KriminalisticnaOznacba2="SKOZI VRATA",
                UporabljenoSredstvo2="239-PLAČILNE KARTICE", UpravnaEnotaStoritve="MARIBOR",
                OpisKraja="NASTANITVENI PROSTOR Z NEPOSREDNO OKOLICO (DVORIŠČE, VRT IPD.)",
                ZaporednaStevilkaOsebeVKD="000002001", StarostniRazred="PRAVNA OSEBA", Spol="PRAVNA OSEBA",
                Skoda="NAD 500.000 EUR",
            ),
            # An offence recorded without any person: every person column is empty.
            _row(
                ZaporednaStevilkaKD="000003", PUStoritveKD="NI PODATKA", OpisKD="KZ08/186-/3// - NEUPRAVIČENA PROIZVODNJA",
                PoglavjeKD="KD ZOPER ČLOVEKOVO ZDRAVJE", VrstaZakljucnegaDokumenta="POROČILO",
                ZaporednaStevilkaOsebeVKD=None, VrstaOsebe=None, StarostniRazred=None, Spol=None,
                Drzavljanstvo=None, Poskodba=None, VplivAlkohola=None, VplivMamil=None, OrganiziranaZdruzba=None,
                Skoda=None,
            ),
        ],
    )

    result = duckdb.connect().execute(
        f"SELECT * FROM ({_local_facade_sql({2025: kd2025})}) ORDER BY offence_id, person_id"
    )

    assert [d[0] for d in result.description] == COLUMNS
    assert [d[1] for d in result.description] == [COLUMN_TYPES.get(column, "VARCHAR") for column in COLUMNS]
    rows = result.fetchall()
    assert len(rows) == 4
    victim, suspect, legal_person, no_person = rows
    assert victim[:15] == (
        2025, "000001", "000001001", date(2025, 6, 1), 15, "15:00-15:59", "SREDA", 3,
        "PU LJUBLJANA", False, "KZ12", "KZ12/204*/2/S/", 204, "TATVINA", "KD ZOPER PREMOŽENJE",
    )
    assert victim[15:19] == (False, False, False, False)
    assert victim[19:29] == (
        "PREGON NA PREDLOG - O", None, None, "048-DENAR", None, None, None, "LJUBLJANA", "PRODAJNI PROSTOR", "OVADBA",
    )
    assert victim[29:] == ("ŽRTEV", "34-44", "ŽENSKI", "SLOVENSKO", "BREZ POŠKODBE", "NN", "NN", False, "100 - 1.000 EUR")
    # The suspect shares the offence attributes and carries its own person attributes.
    assert suspect[:15] == victim[:2] + ("000001002",) + victim[3:9] + (True,) + victim[10:15]
    assert suspect[29:] == ("OVADENI OSUMLJENEC", "18-24", "MOŠKI", "TUJE", None, "DA", "NE", True, "100 - 1.000 EUR")
    # Flags, markers, means, a pre-file-year commission month and the midnight band.
    assert legal_person[1:9] == ("000002", "000002001", date(1999, 12, 1), 0, "00:00-00:59", "NEDELJA", 7, "PU MARIBOR")
    assert legal_person[10:19] == ("KZ12", "KZ12/205*/1/1 S/", 205, "VELIKA TATVINA", "KD ZOPER PREMOŽENJE", True, True, True, True)
    assert legal_person[19:24] == ("Z VLOMOM- O", "SKOZI VRATA", None, "048-DENAR", "239-PLAČILNE KARTICE")
    assert legal_person[30:32] == ("PRAVNA OSEBA", "PRAVNA OSEBA")
    assert legal_person[-1] == "NAD 500.000 EUR"
    # No-person offence: KZ08 code with a hyphen, report instead of complaint, NULL person columns.
    assert no_person[1:3] == ("000003", None)
    assert no_person[10:15] == ("KZ08", "KZ08/186-/3//", 186, "NEUPRAVIČENA PROIZVODNJA", "KD ZOPER ČLOVEKOVO ZDRAVJE")
    assert no_person[28] == "POROČILO"
    assert no_person[29:] == (None,) * 9


def test_policija_si_facade_reads_the_2009_headers_by_position_and_prunes_on_file_year(tmp_path: Path) -> None:
    kd2009 = tmp_path / "kd2009.csv"
    _write_csv(
        kd2009,
        HEADERS_2009,
        [
            _row(
                MesecStoritve="03.2009", PUStoritveKD="PU CELJE", OpisKD="KZ08/204-/2/S/ - TATVINA",
                UpravnaEnotaStoritve="CELJE", LetoZakljucnegaDokumenta="2009", ZaporednaStevilkaOsebeVKD="000001001",
            ),
        ],
    )
    kd2025 = tmp_path / "kd2025.csv"
    _write_csv(kd2025, SOURCE_HEADERS, [_row(), _row(ZaporednaStevilkaOsebeVKD="000001002", VrstaOsebe="OSTALO")])
    con = duckdb.connect()
    facade = _local_facade_sql({2009: kd2009, 2025: kd2025})

    assert con.execute(f"SELECT file_year, count(*), count(DISTINCT offence_id) FROM ({facade}) GROUP BY 1 ORDER BY 1").fetchall() == [
        (2009, 1, 1),
        (2025, 2, 1),
    ]
    assert con.execute(
        f"SELECT file_year, offence_id, commission_month, police_directorate, criminal_code, offence_code, offence_article, administrative_unit, closing_document "
        f"FROM ({facade}) WHERE file_year = 2009"
    ).fetchall() == [(2009, "000001", date(2009, 3, 1), "PU CELJE", "KZ08", "KZ08/204-/2/S/", 204, "CELJE", "OVADBA")]
    # The file_year filter prunes the file list before any CSV is parsed.
    plan = con.execute(f"EXPLAIN SELECT count(*) FROM ({facade}) WHERE file_year = 2025").fetchall()[0][1]
    assert "Scanning Files: 1/2" in plan


def test_policija_si_hints_explain_person_grain_file_year_and_slovene_labels() -> None:
    table = _table()
    hints = table["columns_hint"]

    assert "count(DISTINCT offence_id)" in hints["offence_id"]
    assert "Restarts" in hints["offence_id"]
    assert "NULL" in hints["person_id"]
    assert "closing document" in hints["file_year"]
    assert "WHERE file_year = 2025" in hints["file_year"]
    assert "09.1989" in hints["commission_month"]
    assert "hour = 0" in hints["hour"]
    assert "1 = Monday" in hints["weekday_iso"]
    for directorate in ("PU LJUBLJANA", "PU MARIBOR", "PU CELJE", "PU KOPER", "PU KRANJ", "PU NOVO MESTO", "PU MURSKA SOBOTA", "PU NOVA GORICA", "GPU"):
        assert directorate in hints["police_directorate"]
    assert "KZ12/204*/2/S/" in hints["offence_code"]
    assert "204 = tatvina" in hints["offence_article"]
    assert "single space" in hints["organised_crime"]
    assert "58 real units" in hints["administrative_unit"]
    assert "OVADBA" in hints["closing_document"] and "POROČILO" in hints["closing_document"]
    for role in ("ŽRTEV", "OVADENI OSUMLJENEC", "OSTALO", "NEOVADENI OSUMLJENEC (ARHIV)"):
        assert role in hints["person_role"]
    assert "PRAVNA OSEBA" in hints["age_class"]
    assert "'NN' (unknown" in hints["alcohol_influence"]
    assert "A band, not an amount" in hints["damage_class"]
    warnings = "\n".join(table["warnings"])
    assert "Person-level rows" in warnings
    assert "not the year of commission" in warnings
    assert "36% of its offences were committed before 2025" in warnings
    assert "tiny cells" in warnings
    assert "second weekend of February" in warnings
