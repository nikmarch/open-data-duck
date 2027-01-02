from __future__ import annotations

import re
from pathlib import Path

import duckdb

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "mamh.municipal-elections"
NAMESPACE = "odd.mamh_municipal_elections.latest"
BASE = "https://donneesouvertes.affmunqc.net/election_municipale/"
MUNICIPAL_FILES = {
    2005: "elec2005.csv",
    2009: "elec2009.csv",
    2013: "elec2013.csv",
    2017: "elec2017.csv",
    2021: "Elec2021_Mun.csv",
    2025: "Elec2025_Mun.csv",
}
MRC_FILES = {2021: "Elec2021_MRC.csv", 2025: "Elec2025_MRC.csv"}
CANDIDATE_COLUMNS = [
    "election_year", "municipality_code", "municipality", "municipality_type", "mrc_code", "mrc",
    "region_code", "region", "borough_code", "borough", "district", "post_id", "post_type",
    "post_type_source", "last_name", "first_name", "incumbent", "party", "electors", "votes",
    "rejected_ballots", "status",
]  # fmt: skip
COUNTY_HEAD_COLUMNS = [
    "election_year", "mrc_code", "mrc", "post_type", "last_name", "first_name", "incumbent",
    "electors", "votes", "rejected_ballots", "status",
]  # fmt: skip
BLOCKED_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
    "getvariable", "current_setting", "duckdb_settings", "duckdb_secrets",
}  # fmt: skip

# Header and first records of the real files, enough to exercise every reader branch.
SAMPLES = {
    "elec2005.csv": (
        "mun_c,mun_n,reg_c,reg_n,arr_c,arr_n,poste_c,type_poste_c,type_poste_d,nom,prenom,parti_n,"
        "nb_electeurs,nb_votes_candidat,nb_votes_rejetes,statut_candidat_d\r\n"
        "66023,Montréal,6,Montréal,,,0,1,Mairie,Tremblay,Gérald,Équipe Tremblay - Union Montréal,1113059,202302,12482,Élu\r\n"
        "1023,Les Îles-de-la-Madeleine,11,Gaspésie--Îles-de-la-Madeleine,,,1,3,Conseiller de ville,Vigneau,Sara,,2855,,,Élu sans opposition\r\n"
        '57030,Otterburn Park,16,Montérégie,,,2,3,Conseiller de ville,"Lejeune, Michel",Marilyn,,1116,280,17,Élu\r\n'
    ),
    "elec2009.csv": (
        "mun_c,mun_n,reg_c,reg_n,arr_c,arr_n,poste_c,type_poste_c,type_poste_d,nom,prenom,sortant,parti_n,"
        "nb_electeurs_maire,nb_votes_candidat,nb_votes_rejetes,statut_candidat_d\r\n"
        "66023,Montréal,6,Montréal,,,0,M,Maire,Tremblay,Gérald,SORTA,Équipe Tremblay - Union Montréal,1100206,159020,9000,Élu\r\n"
        "66023,Montréal,6,Montréal,REM21,Le Plateau-Mont-Royal,1,MA,Maire d'arrondissement,Ferrandez,Luc,NONSO,Projet Montréal,,20000,300,Élu\r\n"
        "8080,Baie-des-Sables,1,Bas-Saint-Laurent,,,0,M,Maire,vacant,Poste,,,545,,0,\r\n"
    ),
    "elec2013.csv": (
        "\ufeffmun_c,mun_n,reg_c,reg_n,arr_c,arr_n,poste_c,type_poste_c,type_poste_d,nom,prenom,sortant,parti_n,"
        "nb_electeurs_maire,nb_votes_candidat,nb_votes_rejetes,statut_candidat_d\r\n"
        "66023,Montréal,6,Montréal,,,0,M,Maire,CODERRE,Denis,NONSO,Équipe Denis Coderre pour Montréal,1101998,149467,8000,Élu\r\n"
        "1023,Les Îles-de-la-Madeleine,11,Gaspésie--Îles-de-la-Madeleine,,,17.1,C,Conseiller,Arseneau,Joël,SORTA,,10520,0,0,Désistement\r\n"
    ),
    "elec2017.csv": (
        "mun_c,mun_n,reg_c,reg_n,arr_c,dist_n,arr_n,poste_c,type_poste_c,type_poste_d,nom,prenom,sortant,parti_n,"
        "nb_electeurs_maire,nb_votes_candidat,nb_votes_rejetes,statut_candidat_d\r\n"
        "66023,Montréal,6,Montréal,,,,0,M,Maire,PLANTE,Valérie,Nouveau,Projet Montréal - Équipe Valérie Plante,1142948,243594,7000,Élu\r\n"
        "58227,Longueuil,16,Montérégie,,de Greenfield Park (d'arrondissement),,\"10,1\",C,Conseiller,BEAUDOIN,Robert,Sortant,,5000,1200,20,Élu\r\n"
        "7030,Saint-Léon-le-Grand,1,Bas-Saint-Laurent,,,,4,C,Conseiller,,,,,,,,Poste vacant\r\n"
    ),
    "Elec2021_Mun.csv": (
        '\ufeff"Code de la\nmunicipalité",Nom de la municipalité,"Type de\nmunicipalité","Code\nde la\nMRC",Nom de la MRC,'
        '"Code de la\nrégion\nadministrative","Nom de la région\nadministrative","Code de\nl\'arrondissement",'
        'Nom de l\'arrondissement,Nom du district électoral,"Identifiant\ndu poste","Code\ndu\ntype\nde\nposte",'
        'Type de poste,Nom,Prénom,Sortant,"Nom du parti ou de\nl\'équipe","Nombre\nd\'électeurs",'
        '"Nombre\nde votes\nreçus\npar le\ncandidat","Nombre\nde\nvotes\nrejetés","Statut du\ncandidat"\r\n'
        '66023,Montréal,Ville, ,Hors MRC,6,Montréal,., , ,0,MA,Maire,Plante,Valérie,"Sortant\n(même\nposte)",'
        '"Projet Montréal - Équipe\nValérie Plante",1111100,217986,7687,Élu\r\n'
        "1023,Les Îles-de-la-Madeleine,Municipalité, ,Hors MRC,11,Gaspésie—Îles-de-la-Madeleine,., ,L'Étang-du-Nord,2,CV,"
        'Conseiller,Lafrance,Hugues,"Nouveau\ncandidat", ,2855,0,.,"Élu sans\nopposition"\r\n'
        '80005,Notre-Dame-de-la-Salette,Municipalité,800,Papineau,7,Outaouais,., , ,3,CV,Conseiller, , , , ,.,.,.,"Poste\nvacant"\r\n'
    ),
    "Elec2025_Mun.csv": (
        "Code de la municipalité,Nom de la municipalité,Type de municipalité,Code la MRC,Nom de la MRC,"
        "Code de la région administrative,Nom de la région administrative,Code de l'arrondissement,Nom de l'arrondissement,"
        "Nom du district électoral,Identifiant du poste,Code du type de poste,Type de poste,Nom,Prénom,Sortant,"
        "Nom du parti ou de l'équipe,Nombre d'électeurs,Nombre de votes reçus par la candidat,Nombre de votes rejetés,Statut du candidat\r\n"
        "66023,Montréal,Ville,,Hors MRC,6,Montréal,,,,0,MA,Maire,Martinez Ferrada,Soraya,Nouveau candidat,"
        "Ensemble Montréal - Équipe Soraya,1135883,178618,9550,Élu\r\n"
        "7005,Sainte-Marguerite-Marie,Municipalité,070,MRC La Matapédia ,1,Bas-Saint-Laurent,,,,0,MA,Maire,Landry,Marlène,"
        "Sortant (même poste),,0,0,,Élu sans opposition\r\n"
        "42100,Saint-Claude,Municipalité,420,MRC Le Val-Saint-François ,5,Estrie,,,,6,CV,Conseiller,Michaud,Cindy,Nouveau candidat,,224,36,0,Égalité\r\n"
        "46005,Abercorn,Village,460,MRC Brome-Missisquoi ,5,Estrie,,,,5,CV,Conseiller,,,,,0,,,Vacant\r\n"
    ),
    "Elec2021_MRC.csv": (
        "\ufeffmun_type,mrc_c,mrc_n,type_poste_c,type_poste_d,nom,prenom,sortant,nb_electeurs_prefet,nb_votes_candidat,"
        "nb_votes_rejetes,statut_candidat_d\r\n"
        "MRC,20,Le Rocher-Percé,PR,Préfet,Parisé,Samuel,Nouveau candidat,15083,2576,186,Élu\r\n"
        "MRC,630,Montcalm,PR,Préfet,Massé,Patrick,Nouveau candidat,45452,6994,868,Élu\r\n"
    ),
    "Elec2025_MRC.csv": (
        'Type de municpalité,"Code de la\nMRC",Nom de la MRC,"Code\ndu\ntype\nde\nposte",Type de poste,Nom,Prénom,Sortant,'
        '"Nombre\nd\'électeurs","Nombre\nde votes\nreçus\npar le\ncandidat","Nombre\nde\nvotes\nrejetés","Statut du\ncandidat"\r\n'
        "MRC,020,Le Rocher-Percé,PR,Préfet,Parisé,Samuel,Sortant (même poste),0,0,,Élu sans opposition\r\n"
        "MRC,770,Les Pays-d'en-Haut,PR,Préfet,Hamé,Catherine,Nouveau candidat,45359,9217,532,Élu\r\n"
    ),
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


def _select_list(sql: str) -> str:
    start = sql.index("\nSELECT ")
    return sql[start : sql.index("\nFROM ", start)]


def _after_from(sql: str) -> str:
    match = re.search(r"\n(WHERE|ORDER BY) ", sql)
    assert match is not None
    return sql[match.start() :]


def _local_sql(path: str, tmp_path: Path) -> str:
    for name, text in SAMPLES.items():
        (tmp_path / name).write_text(text, encoding="utf-8", newline="")
    return path.replace(BASE, str(tmp_path) + "/")


def test_municipal_elections_is_a_cc_by_csv_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["categories"] == ["elections"]
    assert source["geography"] == [{"level": "state", "code": "CA-QC"}]
    assert source["license_url"] == "https://www.donneesquebec.ca/licence/#cc-by"
    assert "CC BY 4.0" in source["attribution"]
    assert "Ministère des Affaires municipales et de l'Habitation" in source["attribution"]
    assert "resultats-des-elections-municipales-generales" in source["attribution"]
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["release"]["latest"]["method"] == "static-url"
    assert source["release"]["latest"]["source_release"] == "2026-08-25"
    assert source["discovery"]["namespace"] == NAMESPACE
    assert list(_tables()) == ["candidates", "county_heads"]


def test_municipal_elections_discovery_sql_is_safe_and_parses() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]
    # Native ValidateSourceControlledSql rejects any semicolon and blocked tokens.
    assert discover_sql.count(";") == 1
    assert not set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower())) & BLOCKED_TOKENS

    rows = _discovery_rows()
    assert set(rows) == {"candidates", "county_heads"}
    for _name, reader, path in rows.values():
        assert reader == "sql"
        assert ";" not in path
        assert len(duckdb.connect().extract_statements(path)) == 1

    candidates = rows["candidates"][2]
    assert candidates.count(" UNION ALL ") == 5
    for year, file in MUNICIPAL_FILES.items():
        assert f"SELECT {year} AS election_year" in candidates, year
        assert f"read_csv('{BASE}{file}'" in candidates, file
    # Codes stay text; counts are typed so a new marker fails loudly instead of widening to VARCHAR.
    assert candidates.count("'poste_c': 'VARCHAR'") == 6
    assert candidates.count("'nb_votes_candidat': 'BIGINT'") == 5
    # The 2021 file has line breaks inside its header: no sniffing, header row dropped by the code filter.
    messy_2021 = candidates[candidates.index("Elec2021_Mun.csv") :]
    assert "auto_detect = false, header = false, delim = ',', quote = '\"', strict_mode = false" in messy_2021
    assert "WHERE TRY_CAST(mun_c AS BIGINT) IS NOT NULL" in messy_2021

    county_heads = rows["county_heads"][2]
    assert county_heads.count(" UNION ALL ") == 1
    for year, file in MRC_FILES.items():
        assert f"SELECT {year} AS election_year" in county_heads, year
        assert f"read_csv('{BASE}{file}'" in county_heads, file
    assert "lpad(CAST(mrc_c AS VARCHAR), 3, '0') AS mrc_code" in county_heads
    assert "WHERE TRY_CAST(mrc_c AS BIGINT) IS NOT NULL" in county_heads


def test_candidates_reader_sql_stacks_and_harmonises_the_yearly_files(tmp_path: Path) -> None:
    local_sql = _local_sql(_discovery_rows()["candidates"][2], tmp_path)
    connection = duckdb.connect()
    relation = connection.sql(local_sql)
    assert relation.columns == CANDIDATE_COLUMNS
    types = dict(zip(relation.columns, (str(t) for t in relation.types)))
    assert types["election_year"] == "INTEGER"
    assert types["municipality_code"] == "BIGINT"
    assert types["mrc_code"] == "VARCHAR"
    assert types["post_id"] == "VARCHAR"
    assert types["electors"] == "BIGINT"
    assert types["votes"] == "BIGINT"
    assert types["rejected_ballots"] == "BIGINT"

    rows = {
        (row[0], row[1], row[11]): dict(zip(relation.columns, row))
        for row in relation.fetchall()
    }
    # 18 sample rows, the 2021 header row dropped.
    assert len(rows) == 18
    assert sorted({key[0] for key in rows}) == sorted(MUNICIPAL_FILES)

    # Post and incumbency labels are harmonised; the source post label survives.
    mayors = {year: rows[(year, 66023, "0")] for year in MUNICIPAL_FILES}
    assert {m["post_type"] for m in mayors.values()} == {"Maire"}
    assert mayors[2005]["post_type_source"] == "Mairie"
    assert mayors[2005]["incumbent"] is None
    assert mayors[2009]["incumbent"] == "Sortant"
    assert mayors[2013]["incumbent"] == "Nouveau candidat"
    assert mayors[2017]["incumbent"] == "Nouveau candidat"
    assert mayors[2021]["incumbent"] == "Sortant (même poste)"
    assert mayors[2025]["incumbent"] == "Nouveau candidat"
    assert [mayors[year]["votes"] for year in sorted(mayors)] == [202302, 159020, 149467, 243594, 217986, 178618]
    assert [mayors[year]["electors"] for year in sorted(mayors)] == [1113059, 1100206, 1101998, 1142948, 1111100, 1135883]
    assert rows[(2005, 1023, "1")]["post_type"] == "Conseiller"
    assert rows[(2005, 1023, "1")]["post_type_source"] == "Conseiller de ville"
    assert rows[(2005, 1023, "1")]["votes"] is None  # acclaimed rows of 2005 carry no vote count
    assert rows[(2009, 66023, "1")]["post_type"] == "Maire d'arrondissement"
    assert rows[(2009, 66023, "1")]["borough_code"] == "REM21"
    assert rows[(2009, 66023, "1")]["borough"] == "Le Plateau-Mont-Royal"

    # Quoted fields and dotted or comma post ids stay intact.
    assert rows[(2005, 57030, "2")]["last_name"] == "Lejeune, Michel"
    assert rows[(2013, 1023, "17.1")]["status"] == "Désistement"
    assert rows[(2017, 58227, "10,1")]["district"] == "de Greenfield Park (d'arrondissement)"
    assert rows[(2017, 58227, "10,1")]["incumbent"] == "Sortant (même poste)"

    # Vacant posts: blank status + 'vacant' name (2009), 'Poste vacant' (2017, 2021) and 'Vacant' (2025) become one label without a name.
    for key in ((2009, 8080, "0"), (2017, 7030, "4"), (2021, 80005, "3"), (2025, 46005, "5")):
        assert rows[key]["status"] == "Poste vacant", key
        assert rows[key]["last_name"] is None, key
        assert rows[key]["first_name"] is None, key
        assert rows[key]["votes"] is None, key
    assert rows[(2009, 8080, "0")]["electors"] == 545

    # 2021: embedded line breaks collapsed, '.' and ' ' placeholders to NULL, numbers typed.
    plante = mayors[2021]
    assert plante["party"] == "Projet Montréal - Équipe Valérie Plante"
    assert plante["municipality_type"] == "Ville"
    assert plante["mrc_code"] is None and plante["mrc"] == "Hors MRC"
    assert plante["borough_code"] is None and plante["borough"] is None and plante["district"] is None
    assert plante["rejected_ballots"] == 7687
    acclaimed = rows[(2021, 1023, "2")]
    assert acclaimed["status"] == "Élu sans opposition"
    assert acclaimed["incumbent"] == "Nouveau candidat"
    assert acclaimed["district"] == "L'Étang-du-Nord"
    assert acclaimed["votes"] == 0 and acclaimed["rejected_ballots"] is None and acclaimed["electors"] == 2855
    assert rows[(2021, 80005, "3")]["mrc_code"] == "800" and rows[(2021, 80005, "3")]["mrc"] == "Papineau"

    # 2025: MRC prefix dropped, codes kept as text, new statuses pass through.
    landry = rows[(2025, 7005, "0")]
    assert landry["mrc_code"] == "070" and landry["mrc"] == "La Matapédia"
    assert landry["status"] == "Élu sans opposition" and landry["votes"] == 0 and landry["rejected_ballots"] is None
    assert rows[(2025, 42100, "6")]["status"] == "Égalité"
    assert rows[(2025, 42100, "6")]["votes"] == 36


def test_county_heads_reader_sql_reads_both_mrc_files(tmp_path: Path) -> None:
    local_sql = _local_sql(_discovery_rows()["county_heads"][2], tmp_path)
    relation = duckdb.connect().sql(local_sql)
    assert relation.columns == COUNTY_HEAD_COLUMNS
    types = dict(zip(relation.columns, (str(t) for t in relation.types)))
    assert types["mrc_code"] == "VARCHAR"
    assert types["electors"] == "BIGINT" and types["votes"] == "BIGINT" and types["rejected_ballots"] == "BIGINT"
    rows = relation.order("election_year, mrc_code").fetchall()
    assert rows == [
        (2021, "020", "Le Rocher-Percé", "Préfet", "Parisé", "Samuel", "Nouveau candidat", 15083, 2576, 186, "Élu"),
        (2021, "630", "Montcalm", "Préfet", "Massé", "Patrick", "Nouveau candidat", 45452, 6994, 868, "Élu"),
        (2025, "020", "Le Rocher-Percé", "Préfet", "Parisé", "Samuel", "Sortant (même poste)", 0, 0, None, "Élu sans opposition"),
        (2025, "770", "Les Pays-d'en-Haut", "Préfet", "Hamé", "Catherine", "Nouveau candidat", 45359, 9217, 532, "Élu"),
    ]


def test_municipal_elections_validation_pairs_match() -> None:
    tables = _tables()

    candidates = tables["candidates"]
    ref = f"{NAMESPACE}.candidates"
    assert candidates["ref"] == ref
    assert candidates["rows_basis"] == "full"
    (validation,) = candidates["validations"]
    assert validation["id"] == ref
    assert validation["release"] == "latest"
    assert validation["source_release"] == "2026-08-25"
    assert validation["compare"] == "exact"
    assert validation["order_by"] == ["votes DESC", "last_name"]
    assert validation["limit"] == 5
    direct_sql, odd_sql = validation["direct_sql"], validation["odd_sql"]
    assert f"read_csv('{BASE}Elec2025_Mun.csv'" in direct_sql
    assert f"FROM {ref}\n" in odd_sql
    assert "read_" not in odd_sql
    assert _select_list(odd_sql) == "\nSELECT municipality, last_name, party, votes, status"
    for alias in ("municipality", "last_name", "party", "votes", "status"):
        assert f" AS {alias}" in _select_list(direct_sql), alias
    assert "\"Type de poste\" = 'Maire'" in direct_sql
    assert "election_year = 2025 AND post_type = 'Maire'" in odd_sql
    assert _after_from(direct_sql).splitlines()[2:] == _after_from(odd_sql).splitlines()[2:] == [
        "ORDER BY votes DESC, last_name",
        "LIMIT 5;",
    ]

    county_heads = tables["county_heads"]
    ref = f"{NAMESPACE}.county_heads"
    assert county_heads["ref"] == ref
    assert county_heads["rows_basis"] == "full"
    (validation,) = county_heads["validations"]
    assert validation["id"] == ref
    assert validation["compare"] == "exact"
    assert validation["order_by"] == ["votes DESC", "last_name"]
    assert validation["limit"] == 5
    direct_sql, odd_sql = validation["direct_sql"], validation["odd_sql"]
    assert f"read_csv('{BASE}Elec2021_MRC.csv'" in direct_sql
    assert f"FROM {ref}\n" in odd_sql
    assert "read_" not in odd_sql
    assert _select_list(odd_sql) == "\nSELECT mrc, last_name, first_name, votes, status"
    assert "election_year = 2021" in odd_sql
    assert _after_from(direct_sql).splitlines()[1:] == _after_from(odd_sql).splitlines()[2:] == [
        "ORDER BY votes DESC, last_name",
        "LIMIT 5;",
    ]


def test_municipal_elections_hints_and_warnings() -> None:
    tables = _tables()
    candidates = tables["candidates"]
    assert list(candidates["columns_hint"]) == CANDIDATE_COLUMNS
    assert "66023 = Montréal" in candidates["columns_hint"]["municipality_code"]
    assert "'Mairie' in the 2005 file" in candidates["columns_hint"]["post_type"]
    assert "'Poste vacant'" in candidates["columns_hint"]["status"]
    warnings = "\n".join(candidates["warnings"])
    assert "Always filter on one election_year" in warnings
    assert "'Élu' or 'Élu sans opposition'" in warnings
    assert "0 votes" in warnings
    assert "'Désistement'" in warnings and "'Égalité'" in warnings and "'Poste vacant'" in warnings
    assert "repeat on every candidate row of that post" in warnings
    assert "max() per election_year + municipality_code + post_id" in warnings
    assert "municipality_type, mrc_code and mrc exist only from 2021" in warnings
    assert "LERM art. 260" in warnings
    assert "elections_canada.ge45" in warnings

    county_heads = tables["county_heads"]
    assert list(county_heads["columns_hint"]) == COUNTY_HEAD_COLUMNS
    assert "'020' = Le Rocher-Percé" in county_heads["columns_hint"]["mrc_code"]
    warnings = "\n".join(county_heads["warnings"])
    assert "18 in 2021, 21 in 2025" in warnings
    assert "Do not read the table as all 87 MRCs" in warnings
    assert "max() per election_year + mrc_code" in warnings
