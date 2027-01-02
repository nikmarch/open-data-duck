from __future__ import annotations

import json
import re
from pathlib import Path

import duckdb

from odd.registry import load_registry
from odd.source_sql_policy import check_source_sql


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "kiesraad.gemeenteraad"
NAMESPACE = "odd.kiesraad_gemeenteraad.latest"
RELEASE = "gr2026"
BASE_2026 = "https://data.overheid.nl/sites/default/files/dataset/09cf04e7-11ac-4b53-a2cc-baccf95e82fd/resources/"
ZIP_MEMBERS = {
    2014: (
        "https://data.overheid.nl/sites/default/files/dataset/b52387b9-0520-4305-9592-ed5a1fcbb191/resources/"
        "Verkiezingsuitslagen%20Gemeenteraad%202014%20%28CSV%20formaat%29.zip/"
        "GR2014_Stemmen_Per_Lijst_Per_Gemeente_Per_Stembureau.csv"
    ),
    2018: (
        "https://data.overheid.nl/sites/default/files/dataset/278d5537-4911-4f33-8d86-775de403e02f/resources/"
        "Verkiezingsuitslagen%20Gemeenteraad%202018%20%28CSV%20formaat%29.zip/"
        "GR2018_Stemmen_Per_Lijst_Per_Gemeente_Per_Stembureau.csv"
    ),
}
RESULTS_COLUMNS = [
    "Regio", "RegioCode", "OuderRegioCode", "GrootOuderRegioCode", "Partij", "LijstNummer", "LijstNaam",
    "KandidaatNummer", "KandidaatInitialen", "KandidaatVoornaam", "KandidaatTussenvoegsel", "KandidaatAchternaam",
    "KandidaatWoonplaats", "KandidaatGeslacht", "VeldType", "Waarde",
]
LIST_RESULTS_COLUMNS = ["area_code", "area_name", "parent_code", "list_name", "list_number", "votes", "seats"]
CANDIDATE_COLUMNS = [
    "GemeenteCode", "GemeenteNaam", "LijstNummer", "LijstNaam", "KandidaatNummer", "Initialen", "Roepnaam",
    "Tussenvoegsel", "Achternaam", "Woonplaats", "LandCode", "Geslacht",
]
PARTY_CLASS_COLUMNS = ["Partijnaam", "Classificatie"]
POLLING_STATION_COLUMNS = [
    "Verkiezingsjaar", "GemeenteCode", "GemeenteNaam", "Postcode", "StembureauNaam", "StembureauCode",
    "PartijNaam", "AantalStemmen",
]
TABLE_IDS = ["results", "list_results", "candidates", "party_classes", "polling_station_votes"]
BLOCKED_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
    "getvariable", "current_setting", "duckdb_settings", "duckdb_secrets",
}
# Header plus a few rows in the shape of GR2026.csv: the apostrophe of 's-Gravenhage
# must not be sniffed as the quote character, only the KandidaatGekozen rows carry
# LijstNummer, and a list without a seat has no LijstAantalZetels row.
RESULTS_SAMPLE = (
    "Regio;RegioCode;OuderRegioCode;GrootOuderRegioCode;Partij;LijstNummer;LijstNaam;KandidaatNummer;"
    "KandidaatInitialen;KandidaatVoornaam;KandidaatTussenvoegsel;KandidaatAchternaam;KandidaatWoonplaats;"
    "KandidaatGeslacht;VeldType;Waarde\r\n"
    "Nederland;L528;;;;;;;;;;;;;Opkomst;7673235\r\n"
    "'s-Gravenhage;G0518;P28;L528;;;VVD;;;;;;;;LijstAantalStemmen;40000\r\n"
    "'s-Gravenhage;G0518;P28;L528;;;VVD;;;;;;;;LijstAantalZetels;6\r\n"
    "'s-Gravenhage;G0518;P28;L528;;;Blanco (lijst 9);;;;;;;;LijstAantalStemmen;12\r\n"
    "'s-Gravenhage;G0518;P28;L528;;;VVD;1;A.;Anna;van der;Berg;'s-Gravenhage;v;KandidaatAantalStemmen;30000\r\n"
    "'s-Gravenhage;G0518;P28;L528;;2;VVD;1;A.;Anna;van der;Berg;'s-Gravenhage;v;KandidaatGekozen;1\r\n"
)
POLLING_STATION_SAMPLE = (
    '"GemeenteCode";"GemeenteNaam";"Postcode";"StembureauNaam";"StembureauCode";"PartijNaam";"AantalStemmen"\r\n'
    '518;"\'s-Gravenhage";"2511BT";"Stembureau Stadhuis";"SB1";"VVD";250\r\n'
    '518;"\'s-Gravenhage";;"Stembureau Stadhuis";"SB1";"Partij van de Arbeid (P.v.d.A.)";120\r\n'
)


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _tables() -> dict[str, dict]:
    return {table["id"]: table for table in _source()["tables"]}


def _discovery_rows(release: str) -> dict[str, tuple]:
    discover_sql = _source()["discovery"]["discover_sql"].replace("{release}", release)
    rows = duckdb.connect().execute(discover_sql.rstrip().rstrip(";")).fetchall()
    return {row[0]: row for row in rows}


def _select_list(sql: str) -> str:
    """Return the SELECT list (the lines before the FROM clause)."""
    start = sql.index("\nSELECT ")
    return sql[start : sql.index("\nFROM ", start)]


def _after_from(sql: str) -> str:
    """Return the clauses after the FROM target (WHERE / GROUP BY / ORDER BY / LIMIT)."""
    match = re.search(r"\nWHERE ", sql)
    assert match is not None
    return sql[match.start() :]


def _local_sql(path: str, replacements: dict[str, Path]) -> str:
    local = path
    for remote, sample in replacements.items():
        local, count = re.subn(re.escape(remote), str(sample), local)
        assert count == 1, remote
    return local


def test_gemeenteraad_is_a_cc0_source_with_one_election_release() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["license_url"] == "https://creativecommons.org/publicdomain/zero/1.0/deed.nl"
    assert "Kiesraad" in source["attribution"] and "CC0" in source["attribution"]
    assert "Kiesraad" in source["authority"] and "gemeenteraad" in source["authority"]
    assert source["requirements"] == {
        "duckdb_extensions": ["httpfs", {"name": "zipfs", "repository": "community"}]
    }
    assert source["discovery"]["namespace"] == NAMESPACE
    assert list(_tables()) == TABLE_IDS

    release = source["release"]
    assert release["latest"]["method"] == "static-election-id"
    assert release["latest"]["resolve_sql"].strip() == f"SELECT '{RELEASE}' AS release;"
    assert release["latest"]["url"] == "https://data.overheid.nl/dataset/verkiezingsuitslagen-gemeenteraad-2026"
    assert release["latest"]["source_release"] == "2026-04-10"
    assert release["pinned"] == {"duckdb_setting": "kiesraad_gemeenteraad_election", "example": RELEASE}


def test_gemeenteraad_discovery_sql_is_safe_and_maps_every_table_to_a_data_overheid_file() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]
    # Native ValidateSourceControlledSql rejects any semicolon and blocked tokens,
    # and both sql-reader paths are source-controlled SQL checked the same way.
    assert discover_sql.count(";") == 1
    assert not set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower())) & BLOCKED_TOKENS
    check_source_sql(SOURCE_ID, discover_sql.rstrip().rstrip(";"))

    rows = _discovery_rows(RELEASE)
    assert list(rows) == TABLE_IDS
    for name, reader, path, layer, reader_options in rows.values():
        assert layer is None
        if reader == "sql":
            assert reader_options is None
            assert ";" not in path
            assert not set(re.findall(r"[A-Za-z0-9_]+", path.lower())) & BLOCKED_TOKENS
            assert check_source_sql(SOURCE_ID, path) is True
            continue
        assert reader == "read_csv"
        assert path.startswith(BASE_2026)
        options = json.loads(reader_options)
        assert options["delim"] == ";"
        assert options["header"] is True
        # With an explicit columns schema the sniffer picks the apostrophe of
        # 's-Gravenhage as the quote character; pin the real one.
        assert options["quote"] == '"' and options["escape"] == '"'

    results = json.loads(rows["results"][4])["columns"]
    assert rows["results"][2] == f"{BASE_2026}GR2026.csv"
    assert list(results) == RESULTS_COLUMNS
    assert results["RegioCode"] == "VARCHAR"
    assert results["LijstNummer"] == "BIGINT" and results["KandidaatNummer"] == "BIGINT"
    assert results["Waarde"] == "BIGINT"

    candidates = json.loads(rows["candidates"][4])["columns"]
    assert rows["candidates"][2] == f"{BASE_2026}Kandidatenlijsten_GR2026.csv"
    assert list(candidates) == CANDIDATE_COLUMNS
    assert candidates["GemeenteCode"] == "VARCHAR"
    assert candidates["LijstNummer"] == "BIGINT" and candidates["KandidaatNummer"] == "BIGINT"

    party_classes = json.loads(rows["party_classes"][4])["columns"]
    assert rows["party_classes"][2] == f"{BASE_2026}PartijKlassificatie_GR2026.csv"
    assert list(party_classes) == PARTY_CLASS_COLUMNS

    list_results_sql = rows["list_results"][2]
    assert f"read_csv('{BASE_2026}GR2026.csv'" in list_results_sql
    assert "delim = chr(59)" in list_results_sql
    assert "FILTER (VeldType = 'LijstAantalStemmen') AS votes" in list_results_sql
    assert "coalesce(max(Waarde) FILTER (VeldType = 'LijstAantalZetels'), 0) AS seats" in list_results_sql
    assert "GROUP BY ALL" in list_results_sql

    polling_sql = rows["polling_station_votes"][2]
    for year, member in ZIP_MEMBERS.items():
        assert f"SELECT {year} AS Verkiezingsjaar, *" in polling_sql
        assert f"read_csv('zip://{member}'" in polling_sql
    assert polling_sql.count("UNION ALL") == 1
    assert "'GemeenteCode': 'VARCHAR'" in polling_sql and "'Postcode': 'VARCHAR'" in polling_sql
    assert "'AantalStemmen': 'BIGINT'" in polling_sql

    # An unknown election id yields NULL paths so the facade reports "no table" instead of a 404.
    unknown = _discovery_rows("gr1999")
    assert list(unknown) == TABLE_IDS
    assert all(row[2] is None for row in unknown.values())


def test_gemeenteraad_sql_readers_pivot_and_union_local_samples(tmp_path: Path) -> None:
    results_sample = tmp_path / "GR2026.csv"
    results_sample.write_text(RESULTS_SAMPLE, encoding="utf-8")
    rows = _discovery_rows(RELEASE)
    connection = duckdb.connect()

    list_results = connection.execute(
        _local_sql(rows["list_results"][2], {f"{BASE_2026}GR2026.csv": results_sample}) + " ORDER BY votes DESC"
    )
    assert [column[0] for column in list_results.description] == LIST_RESULTS_COLUMNS
    assert list_results.fetchall() == [
        ("G0518", "'s-Gravenhage", "P28", "VVD", 2, 40000, 6),
        ("G0518", "'s-Gravenhage", "P28", "Blanco (lijst 9)", None, 12, 0),
    ]

    polling_2014 = tmp_path / "GR2014.csv"
    polling_2014.write_text(POLLING_STATION_SAMPLE, encoding="utf-8")
    polling_2018 = tmp_path / "GR2018.csv"
    polling_2018.write_text(POLLING_STATION_SAMPLE.replace("250", "300"), encoding="utf-8")
    polling = connection.execute(
        _local_sql(
            rows["polling_station_votes"][2],
            {f"zip://{ZIP_MEMBERS[2014]}": polling_2014, f"zip://{ZIP_MEMBERS[2018]}": polling_2018},
        )
        + " ORDER BY Verkiezingsjaar, AantalStemmen DESC"
    )
    assert [column[0] for column in polling.description] == POLLING_STATION_COLUMNS
    assert polling.fetchall() == [
        (2014, "518", "'s-Gravenhage", "2511BT", "Stembureau Stadhuis", "SB1", "VVD", 250),
        (2014, "518", "'s-Gravenhage", None, "Stembureau Stadhuis", "SB1", "Partij van de Arbeid (P.v.d.A.)", 120),
        (2018, "518", "'s-Gravenhage", "2511BT", "Stembureau Stadhuis", "SB1", "VVD", 300),
        (2018, "518", "'s-Gravenhage", None, "Stembureau Stadhuis", "SB1", "Partij van de Arbeid (P.v.d.A.)", 120),
    ]


def test_gemeenteraad_tables_have_matching_validation_pairs() -> None:
    for table_id, table in _tables().items():
        assert table["ref"] == f"{NAMESPACE}.{table_id}"
        assert table["rows_basis"] == "full"
        (validation,) = table["validations"]
        assert validation["id"] == f"odd.kiesraad_gemeenteraad.{RELEASE}.{table_id}"
        assert validation["release"] == RELEASE
        assert validation["source_release"] == "2026-04-10"
        assert validation["compare"] == "exact"
        assert validation["limit"] == 5
        direct_sql, odd_sql = validation["direct_sql"], validation["odd_sql"]
        assert f"FROM odd.kiesraad_gemeenteraad.{RELEASE}.{table_id}\n" in odd_sql
        assert "read_" not in odd_sql
        assert "INSTALL httpfs; LOAD httpfs;" in direct_sql
        assert "delim = ';'" in direct_sql
        if table_id == "polling_station_votes":
            assert "INSTALL zipfs FROM community;" in direct_sql
            assert f"zip://{ZIP_MEMBERS[2018]}" in direct_sql
            # The facade adds the election year; the direct read of the 2018 member selects it as a literal.
            assert _select_list(direct_sql).replace("2018 AS Verkiezingsjaar", "Verkiezingsjaar") == _select_list(odd_sql)
            assert _after_from(direct_sql) == _after_from(odd_sql).replace("Verkiezingsjaar = 2018 AND ", "")
            continue
        else:
            assert "zipfs" not in direct_sql
            assert BASE_2026 in direct_sql
        if table_id == "list_results":
            # The direct control pivots the long file itself, so only the ORDER BY / LIMIT tail matches.
            assert "GROUP BY ALL" in direct_sql
            assert "\nWHERE area_code = 'G0363'\n" in odd_sql
            assert "\nWHERE RegioCode = 'G0363' AND " in direct_sql
            tail = "\nORDER BY votes DESC, list_name\nLIMIT 5;\n"
            assert direct_sql.endswith(tail) and odd_sql.endswith(tail)
        else:
            assert _select_list(direct_sql) == _select_list(odd_sql)
            assert _after_from(direct_sql) == _after_from(odd_sql)


def test_gemeenteraad_hints_and_warnings_cover_levels_codes_and_years() -> None:
    tables = _tables()

    results = tables["results"]
    assert list(results["columns_hint"]) == RESULTS_COLUMNS
    for veld_type in (
        "Kiesgerechtigden", "Opkomst", "AantalGeldigeStemmen", "AantalOngeldigeStemmen", "AantalBlancoStemmen",
        "LijstAantalStemmen", "LijstAantalZetels", "KandidaatAantalStemmen", "KandidaatGekozen",
    ):
        assert veld_type in results["columns_hint"]["VeldType"]
    results_warnings = "\n".join(results["warnings"])
    assert "Always filter VeldType" in results_warnings
    assert "Never sum across RegioCode levels" in results_warnings
    assert "Lokale partijen" in results_warnings
    assert "LijstNummer is NULL on every row except the KandidaatGekozen rows" in results_warnings
    assert "GROENLINKS and Partij van de Arbeid" in results_warnings

    list_results = tables["list_results"]
    assert list(list_results["columns_hint"]) == LIST_RESULTS_COLUMNS
    list_results_warnings = "\n".join(list_results["warnings"])
    assert "Lokale partijen" in list_results_warnings
    assert "list_number is NULL for every list that won no seat" in list_results_warnings

    candidates = tables["candidates"]
    assert list(candidates["columns_hint"]) == CANDIDATE_COLUMNS
    assert "leading zeros" in candidates["columns_hint"]["GemeenteCode"]
    assert "'male'" in candidates["columns_hint"]["Geslacht"]

    party_classes = tables["party_classes"]
    assert list(party_classes["columns_hint"]) == PARTY_CLASS_COLUMNS
    assert "Lokale partij" in party_classes["columns_hint"]["Classificatie"]

    polling = tables["polling_station_votes"]
    assert list(polling["columns_hint"]) == POLLING_STATION_COLUMNS
    polling_warnings = "\n".join(polling["warnings"])
    assert "Always filter Verkiezingsjaar" in polling_warnings
    assert "StembureauCode repeats across municipalities" in polling_warnings
    assert "without leading zeros" in polling_warnings
    assert "onderzoeksdata" in polling_warnings
    assert "Gooise Meren and Olst-Wijhe" in polling_warnings
    assert "zipfs" in polling_warnings
    assert any("2014 or 2018" in item for item in polling["ask_for"])
