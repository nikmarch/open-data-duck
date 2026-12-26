from __future__ import annotations

import re
from pathlib import Path

import duckdb

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "cnccfp.party-accounts"
NAMESPACE = "odd.cnccfp.latest"
RESOURCE_BASE = "https://www.data.gouv.fr/api/1/datasets/r/"
# exercice -> stable data.gouv.fr resource id of comptes_partis_exercice_<year>.csv
RESOURCES = {
    2021: "cd02859c-d006-4551-a337-3d1955f00569",
    2022: "18579f4b-d74f-4672-8b17-85cecc0dc709",
    2023: "4b43730a-afdc-4992-9c7c-9993eb0c4286",
    2024: "8c53e69e-607a-49d9-98d7-7dabad5ec4a9",
}
TEXT_COLUMNS = ("nom_du_parti", "unite_monetaire")

# Upstream headers that are not a plain lower-case of themselves.
RENAMED = {
    "Total_I": "total_i_fonds_propres",
    "Total_II": "total_ii_provisions",
    "Total_III": "total_iii_dettes",
    "Total_I_1": "total_i_produits_d_activite",
    "Total_II_1": "total_ii_charges_d_activite",
    "Total_III_1": "total_iii_produits_financiers",
    "Total_IV": "total_iv_charges_financieres",
    "Total_V": "total_v_produits_exceptionnels",
    "Total_VI": "total_vi_charges_exceptionnelles",
    "TOTAL_GENERAL_I_+_II_+_III_brut": "total_general_actif_brut",
    "TOTAL_GENERAL_I_+_II_+_III_net": "total_general_actif_net",
    "TOTAL_GENERAL_I_+_II_+_III_+_IV": "total_general_passif",
    "1_RESULTAT_DES_ACTIVITES_I_II": "resultat_des_activites",
    "2_RESULTAT_FINANCIER_III_IV": "resultat_financier",
    "3_RESULTAT_COURANT_I_II_+_III_IV": "resultat_courant",
    "4_RESULTAT_EXCEPTIONNEL_V_VI": "resultat_exceptionnel",
    "Total_des_produits_I_+_III_+_V": "total_des_produits",
    "Total_des_charges_II_+_IV_+VI_+_VII_+_VIII_+_IX": "total_des_charges",
    "Actifs_des_entites_non_significatives_III_net_": "actifs_des_entites_non_significatives_iii_net",
}
HEADLINE_COLUMNS = (
    "cotisations_des_adherents", "cotisations_des_elus", "aide_publique_1ere_fraction",
    "aide_publique_2nde_fraction", "dons_de_personne_physique", "total_des_produits",
    "total_des_charges", "excedent_ou_deficit_d_ensemble",
)
BLOCKED_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
    "getvariable", "current_setting", "duckdb_settings", "duckdb_secrets",
}

# A cut-down upstream header: the real file has 166 columns, this keeps the shape that
# matters (duplicate Total_I/II/III, '+' totals, numbered RESULTAT lines, trailing underscore).
FIXTURE_HEADER = [
    "Code_CNCCFP", "Nom_du_parti", "Unite_monetaire", "Exercice",
    "Terrains_et_constructions_brut", "Terrains_et_constructions_amortissements_et_depreciations",
    "Terrains_et_constructions_net", "Actifs_des_entites_non_significatives_III_net_",
    "TOTAL_GENERAL_I_+_II_+_III_net", "Total_I", "Total_II", "Total_III", "TOTAL_GENERAL_I_+_II_+_III_+_IV",
    "Cotisations_des_adherents", "Aide_publique_1ere_fraction", "Dons_de_personne_physique", "Total_I",
    "Salaires_et_traitements", "Total_II", "1_RESULTAT_DES_ACTIVITES_I_II", "Total_III", "Total_IV",
    "Total_V", "Total_VI", "Total_des_produits_I_+_III_+_V",
    "Total_des_charges_II_+_IV_+VI_+_VII_+_VIII_+_IX", "EXCEDENT_OU_DEFICIT_D_ENSEMBLE",
]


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


def _reader_sql() -> str:
    return _discovery_row()[2]


def _facade_columns(path: str) -> list[str]:
    return re.findall(r" AS ([a-z0-9_]+)(?:,| FROM )", path)


def _sniffed_headers(raw: list[str]) -> list[str]:
    seen: dict[str, int] = {}
    out = []
    for name in raw:
        if name in seen:
            seen[name] += 1
            out.append(f"{name}_{seen[name]}")
        else:
            seen[name] = 0
            out.append(name)
    return out


def _local_facade_sql(files: dict[int, Path]) -> str:
    """Point the discovery SQL at local fixture files and keep only the columns they carry."""
    path = _reader_sql()
    for year, local in files.items():
        url = f"'{RESOURCE_BASE}{RESOURCES[year]}'"
        assert url in path, year
        path = path.replace(url, f"'{local}'")
    assert RESOURCE_BASE not in path
    select, _, rest = path.partition(" FROM read_csv(")
    keep = set(_sniffed_headers(FIXTURE_HEADER))
    # One select item per ' AS <facade_column>'; the item text runs up to the next ', '.
    items = re.findall(r'(?:^|, )((?:CASE |TRY_CAST\(|nullif\().*? AS [a-z0-9_]+)(?=, |$)', select[len("SELECT "):])
    assert len(items) == 167, len(items)

    def wanted(item: str) -> bool:
        if item.startswith("CASE "):
            return True
        match = re.search(r'"([^"]+)"', item)
        assert match, item
        return match.group(1) in keep

    items = [item for item in items if wanted(item)]
    return "SELECT " + ", ".join(items) + " FROM read_csv(" + rest


def _write_fixture(path: Path, rows: list[dict[str, str]]) -> None:
    """Rows are keyed by sniffed header (Total_I, Total_I_1, ...); unset cells are '0'."""
    sniffed = _sniffed_headers(FIXTURE_HEADER)
    lines = [";".join(FIXTURE_HEADER)]
    for row in rows:
        assert not set(row) - set(sniffed), set(row) - set(sniffed)
        lines.append(";".join(row.get(name, "0") for name in sniffed))
    path.write_bytes(("\ufeff" + "\r\n".join(lines) + "\r\n").encode("utf-8"))


def test_cnccfp_party_accounts_is_a_keyless_licence_ouverte_csv_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["categories"] == ["elections", "finance-fiscal"]
    assert source["geography"] == [{"level": "country", "code": "FR"}]
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["license_url"] == "https://www.etalab.gouv.fr/licence-ouverte-open-licence/"
    assert "Licence Ouverte / Open Licence 2.0" in source["attribution"]
    assert "CNCCFP" in source["attribution"]
    assert "comptes-des-partis-et-groupements-politiques" in source["attribution"]
    assert "11 March 1988" in source["authority"]
    assert source["release"]["latest"]["method"] == "static-url"
    assert source["release"]["latest"]["url"] == "https://www.data.gouv.fr/api/1/datasets/53699158a3a729239d203c2f/"
    assert source["release"]["latest"]["source_release"] == "2026-02-10"
    assert source["discovery"]["namespace"] == NAMESPACE
    assert [table["id"] for table in source["tables"]] == ["party_accounts"]
    for legacy_field in ("duckdb", "description", "homepage", "ai", "tags", "topics"):
        assert legacy_field not in source


def test_cnccfp_party_accounts_table_is_table_first() -> None:
    table = _table()

    assert table["ref"] == f"{NAMESPACE}.party_accounts"
    assert table["rows_estimate"] > 0
    assert table["rows_basis"] == "full"
    assert re.fullmatch(r"\d{4}-\d{2}-\d{2}", table["rows_as_of"])
    assert "one row is one party or group" in table["description"].casefold()
    assert "2021-2024" in table["description"]
    assert len(table["columns_hint"]) == 167
    assert list(table["columns_hint"]) == _facade_columns(_reader_sql())
    assert list(table["columns_hint"])[:4] == ["code_cnccfp", "nom_du_parti", "unite_monetaire", "exercice"]
    assert list(table["columns_hint"])[-3:] == ["total_des_charges", "excedent_ou_deficit_d_ensemble", "fichier_exercice"]
    for column in HEADLINE_COLUMNS:
        assert "DECIMAL(18,2)" in table["columns_hint"][column], column
    assert "stable across exercices" in table["columns_hint"]["code_cnccfp"]
    assert "XPF" in table["columns_hint"]["unite_monetaire"]
    assert "671" in table["columns_hint"]["exercice"]
    assert "(code_cnccfp, exercice, fichier_exercice)" in table["columns_hint"]["fichier_exercice"]


def test_cnccfp_party_accounts_validation_pair_matches_the_facade() -> None:
    table = _table()
    [validation] = table["validations"]
    reader = _reader_sql()

    assert validation["id"] == table["ref"]
    assert validation["release"] == "latest"
    assert validation["source_release"] == "2026-02-10"
    assert validation["compare"] == "exact"
    assert validation["limit"] == 3
    assert validation["order_by"] == ["code_cnccfp"]
    assert "WHERE exercice = 2024 AND code_cnccfp IN (13, 40, 42)" in validation["direct_sql"]
    assert "WHERE exercice = 2024 AND code_cnccfp IN (13, 40, 42)" in validation["odd_sql"]
    assert f"FROM {table['ref']}" in validation["odd_sql"]
    assert "read_csv" not in validation["odd_sql"]
    # The direct side is the discovery reader with a literal ';' instead of chr(59).
    assert reader.replace("chr(59)", "';'") in validation["direct_sql"]
    for year, resource in RESOURCES.items():
        assert f"'{RESOURCE_BASE}{resource}'" in validation["direct_sql"], year
    assert "INSTALL httpfs; LOAD httpfs;" in validation["direct_sql"]


def test_cnccfp_party_accounts_discovery_is_safe_source_controlled_sql() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]

    assert not set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower())) & BLOCKED_TOKENS
    # Native validation rejects any semicolon, so the CSV delimiter is chr(59).
    assert discover_sql.count(";") == 1
    assert "chr(59)" in discover_sql
    assert "';'" not in discover_sql

    name, reader, path = _discovery_row()
    assert (name, reader) == ("party_accounts", "sql")
    assert ";" not in path
    assert not set(re.findall(r"[A-Za-z0-9_]+", path.lower())) & BLOCKED_TOKENS
    assert path.count("read_csv(") == 1
    assert "delim = chr(59), quote = '\"', header = true, all_varchar = true, filename = true)" in path
    urls = re.findall(r"'(https://[^']+)'", path)
    assert set(urls) == {f"{RESOURCE_BASE}{resource}" for resource in RESOURCES.values()}
    # Every URL appears once in the file list and once in the fichier_exercice CASE.
    for resource in RESOURCES.values():
        assert path.count(f"'{RESOURCE_BASE}{resource}'") == 2
    for year, resource in RESOURCES.items():
        assert f"WHEN filename = '{RESOURCE_BASE}{resource}' THEN {year}" in path


def test_cnccfp_party_accounts_reader_renames_every_header_to_unique_snake_case() -> None:
    path = _reader_sql()
    columns = _facade_columns(path)

    assert len(columns) == 167
    assert len(set(columns)) == 167
    assert all(re.fullmatch(r"[a-z][a-z0-9_]*", column) for column in columns)
    for upstream, renamed in RENAMED.items():
        assert f'"{upstream}"' in path, upstream
        assert renamed in columns, renamed
    assert 'TRY_CAST("Code_CNCCFP" AS INTEGER) AS code_cnccfp' in path
    assert 'TRY_CAST("Exercice" AS INTEGER) AS exercice' in path
    assert "nullif(trim(\"Nom_du_parti\"), '') AS nom_du_parti" in path
    assert "nullif(trim(\"Unite_monetaire\"), '') AS unite_monetaire" in path
    amount_casts = re.findall(r"TRY_CAST\(replace\(trim\(\"[^\"]+\"\), ',', '\.'\) AS DECIMAL\(18,2\)\) AS [a-z0-9_]+", path)
    assert len(amount_casts) == 162


def test_cnccfp_party_accounts_facade_casts_amounts_and_tags_the_file(tmp_path: Path) -> None:
    f2021 = tmp_path / "comptes_partis_exercice_2021.csv"
    f2024 = tmp_path / "comptes_partis_exercice_2024.csv"
    # 2021 file: a trailing-space name, a quoted name with an embedded newline, a comma-decimal
    # amount, a spreadsheet scientific-notation cell, and the S.I.E.L. row tagged exercice 2022.
    _write_fixture(f2021, [
        {
            "Code_CNCCFP": "40", "Nom_du_parti": "RASSEMBLEMENT NATIONAL  ", "Unite_monetaire": "EUR", "Exercice": "2021",
            "Terrains_et_constructions_brut": "7420000", "Aide_publique_1ere_fraction": "5178178",
            "Dons_de_personne_physique": "900000", "Total_I": "5", "Total_I_1": "9553471", "Total_II_1": "12325387",
            "1_RESULTAT_DES_ACTIVITES_I_II": "-2771916", "Total_des_produits_I_+_III_+_V": "9553471",
            "Total_des_charges_II_+_IV_+VI_+_VII_+_VIII_+_IX": "12325387", "EXCEDENT_OU_DEFICIT_D_ENSEMBLE": "-2771917",
        },
        {
            "Code_CNCCFP": "1182", "Nom_du_parti": '"GRENOBLE EN GRAND\r\nGRENOBLE EN GRAND"', "Unite_monetaire": "EUR",
            "Exercice": "2021", "Terrains_et_constructions_brut": "2206,06", "Terrains_et_constructions_net": "2206,06",
            "Actifs_des_entites_non_significatives_III_net_": "4,65661E-10",
        },
        {
            "Code_CNCCFP": "671", "Nom_du_parti": "S.I.E.L.", "Unite_monetaire": "EUR", "Exercice": "2022",
            "Total_des_produits_I_+_III_+_V": "361", "EXCEDENT_OU_DEFICIT_D_ENSEMBLE": "361",
        },
    ])
    # 2024 file: a '-' cell and an all-spaces cell (both NULL), an XPF row and a missing currency.
    _write_fixture(f2024, [
        {
            "Code_CNCCFP": "40", "Nom_du_parti": "RASSEMBLEMENT NATIONAL", "Unite_monetaire": "EUR", "Exercice": "2024",
            "Aide_publique_1ere_fraction": "6797831", "Total_des_produits_I_+_III_+_V": "18704246",
            "Total_des_charges_II_+_IV_+VI_+_VII_+_VIII_+_IX": "19220251", "EXCEDENT_OU_DEFICIT_D_ENSEMBLE": "-516005",
        },
        {
            "Code_CNCCFP": "1178", "Nom_du_parti": "GÉNÉRATIONS.NC  ", "Unite_monetaire": "XPF", "Exercice": "2024",
            "Aide_publique_1ere_fraction": "-", "Dons_de_personne_physique": "                         ",
            "Total_des_produits_I_+_III_+_V": "5136896",
        },
        {"Code_CNCCFP": "850", "Nom_du_parti": "LA FORCE DU 13", "Unite_monetaire": "", "Exercice": "2024"},
    ])
    files = {2021: f2021, 2024: f2024}
    for year in (2022, 2023):
        # Header-only files for the years this fixture does not exercise.
        files[year] = tmp_path / f"comptes_partis_exercice_{year}.csv"
        _write_fixture(files[year], [])

    sql = _local_facade_sql(files)
    result = duckdb.connect().execute(
        f"SELECT code_cnccfp, nom_du_parti, unite_monetaire, exercice, fichier_exercice, "
        f"terrains_et_constructions_brut, actifs_des_entites_non_significatives_iii_net, "
        f"aide_publique_1ere_fraction, dons_de_personne_physique, total_i_fonds_propres, total_i_produits_d_activite, "
        f"resultat_des_activites, total_des_produits, total_des_charges, excedent_ou_deficit_d_ensemble "
        f"FROM ({sql}) ORDER BY fichier_exercice, code_cnccfp"
    )

    types = [d[1] for d in result.description]
    assert types == ["INTEGER", "VARCHAR", "VARCHAR", "INTEGER", "INTEGER"] + ["DECIMAL(18,2)"] * 10
    rows = result.fetchall()
    assert [(r[0], r[1], r[2], r[3], r[4]) for r in rows] == [
        (40, "RASSEMBLEMENT NATIONAL", "EUR", 2021, 2021),
        (671, "S.I.E.L.", "EUR", 2022, 2021),
        (1182, "GRENOBLE EN GRAND\r\nGRENOBLE EN GRAND", "EUR", 2021, 2021),
        (40, "RASSEMBLEMENT NATIONAL", "EUR", 2024, 2024),
        (850, "LA FORCE DU 13", None, 2024, 2024),
        (1178, "GÉNÉRATIONS.NC", "XPF", 2024, 2024),
    ]
    by_key = {(r[0], r[4]): r for r in rows}
    rn_2021 = by_key[(40, 2021)]
    assert [str(v) for v in rn_2021[5:]] == [
        "7420000.00", "0.00", "5178178.00", "900000.00", "5.00", "9553471.00",
        "-2771916.00", "9553471.00", "12325387.00", "-2771917.00",
    ]
    grenoble = by_key[(1182, 2021)]
    assert str(grenoble[5]) == "2206.06"
    assert str(grenoble[6]) == "0.00"
    nc = by_key[(1178, 2024)]
    assert nc[7] is None and nc[8] is None
    assert str(nc[12]) == "5136896.00"
    rn_2024 = by_key[(40, 2024)]
    assert str(rn_2024[7]) == "6797831.00"
    assert str(rn_2024[14]) == "-516005.00"


def test_cnccfp_party_accounts_hints_explain_key_currency_and_funding() -> None:
    table = _table()

    warnings = "\n".join(table["warnings"])
    folded = warnings.casefold()
    assert "unite_monetaire = 'EUR'" in warnings
    assert "(code_cnccfp, exercice, fichier_exercice)" in warnings
    assert "671" in warnings
    assert "aide_publique_1ere_fraction" in warnings
    assert "aide_publique_2nde_fraction" in warnings
    assert "7,500 eur" in folded
    assert "total_i_fonds_propres" in warnings
    assert "total_i_produits_d_activite" in warnings
    assert "chr(59)" in warnings
    assert "decimal(18,2)" in folded
    assert "2026-02-10" in warnings
    assert "xlsx" in folded
    assert "datagouv.elections" in warnings
    assert "smoke sample on 2026-12-26" in folded

    ask_for = "\n".join(table["ask_for"]).casefold()
    assert "code_cnccfp" in ask_for
    assert "exercice" in ask_for
    assert "unite_monetaire" in ask_for
