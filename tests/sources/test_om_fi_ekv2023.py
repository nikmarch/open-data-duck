from __future__ import annotations

import re
from datetime import datetime
from pathlib import Path

import duckdb

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "om_fi.ekv2023"
NAMESPACE = "odd.om_fi.ekv2023"
BASE_URL = "zip://https://tulospalvelu.vaalit.fi/EKV-2023/"
MEMBERS = {
    "party_results": "ekv-2023_puo_maa.csv.zip/ekv-2023_tpat_maa.csv",
    "candidate_results": "ekv-2023_ehd_maa.csv.zip/ekv-2023_teat_maa.csv",
    "area_results": "ekv-2023_alu_maa.csv.zip/ekv-2023_taat_maa.csv",
}
# Field counts from the Ministry's CSV record description (each record also
# ends with ';', which read_csv turns into one extra empty column).
FIELD_COUNTS = {"party_results": 53, "candidate_results": 45, "area_results": 114}
BLOCKED_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
    "getvariable", "current_setting", "duckdb_settings", "duckdb_secrets",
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


def _record(fields: dict[int, str], count: int) -> str:
    # Fixed-width-style record: 1-based spec field number -> value, blanks padded.
    return "".join(f"{fields.get(n, '    ')};" for n in range(1, count + 1))


def _write_fixtures(tmp_path: Path) -> dict[str, Path]:
    party = {
        1: "E   ", 2: "**", 3: "***", 4: "M", 5: "****", 6: "***", 7: "***", 8: "4     ", 9: "03", 10: "00",
        11: "KOK   ", 12: "SAML  ", 13: "NCP   ", 14: "Koko maa".ljust(40), 15: "Hela landet".ljust(40),
        16: "Kansallinen Kokoomus".ljust(100), 17: "Samlingspartiet".ljust(100),
        18: "National Coalition Party".ljust(100), 19: "0000", 20: "0000", 21: "00", 22: " " * 40, 23: " " * 40,
        24: "EKV-2019  ", 25: "0266690", 26: "0257267", 27: "0523957", 28: "0169", 29: "0171", 30: "0170",
        31: "00038", 32: "KV-2021   ", 39: "0361330", 40: "0283225", 41: "0644555", 42: "0206", 43: "0211",
        44: "0208", 45: "00048", 46: "+0120598", 47: "+0038", 48: "+00010", 49: "+0121932", 50: "-0005",
        51: "V", 52: "T", 53: "20230515101342",
    }
    candidate = {
        1: "E   ", 2: "02", 3: "***", 4: "V", 5: "****", 6: "UUS", 7: "NYL", 8: "23    ", 9: "02", 10: "13",
        11: "12", 12: "PS    ", 13: "SAF   ", 14: "FINNS ", 15: "0338", 16: "Uudenmaan vaalipiiri".ljust(40),
        17: "Nylands valkrets".ljust(40), 18: "Riikka".ljust(50), 19: "Purra".ljust(50), 20: "2", 21: "045",
        22: "kansanedustaja".ljust(200), 23: "257", 24: "Kirkkonummi".ljust(40), 25: "Kyrkslätt".ljust(40),
        26: "FI", 27: " ", 28: "1", 29: "1", 30: "1", 31: "EKV-2019  ", 32: "0005960", 33: "0020836",
        34: "0021758", 35: "0042594", 36: "0072", 37: "0079", 38: "0075", 39: "1", 40: "0102689000",
        41: "0003", 42: "0003", 43: "V", 44: "T", 45: "20230405182237",
    }
    area = {
        1: "E   ", 2: "**", 3: "***", 4: "M", 5: "****", 6: "***", 7: "***", 8: "    ", 9: " ",
        10: "Koko maa".ljust(40), 11: "Hela landet".ljust(40), 12: "0", 13: "0", 14: "4540437", 15: "2187291",
        16: "2353146", 17: "4277487", 20: "00200", 21: "1808", 26: "0721", 27: "3081916", 37: "1761676",
        39: "1348362", 41: "3110038", 42: "1489576", 47: "3078010", 53: "0032028", 55: "0388", 56: "0297",
        57: "0685", 60: "0720", 63: "0122", 64: "1750546", 65: "1345058", 66: "3095604", 69: "0014434",
        72: "1000", 73: "T", 74: "20230515101342",
    }
    paths = {}
    for table_id, fields in (("party_results", party), ("candidate_results", candidate), ("area_results", area)):
        path = tmp_path / f"{table_id}.csv"
        # Unused numeric fields hold zeros upstream; fill them so casts succeed.
        filled = {n: fields.get(n, "0000") for n in range(1, FIELD_COUNTS[table_id] + 1)}
        path.write_bytes((_record(filled, FIELD_COUNTS[table_id]) + "\n").encode("latin-1"))
        paths[table_id] = path
    return paths


def test_om_fi_ekv2023_is_a_ministry_zipfs_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["license_url"] == "https://tulospalvelu.vaalit.fi/EKV-2023/en/ladattavat_tiedostot.html"
    assert "Ministry of Justice, Finland" in source["attribution"]
    assert source["requirements"] == {
        "duckdb_extensions": ["httpfs", {"name": "zipfs", "repository": "community"}],
    }
    assert source["discovery"]["namespace"] == NAMESPACE
    assert list(_tables()) == ["party_results", "candidate_results", "area_results"]
    assert source["release"]["latest"]["source_release"] == "2023-05-15"


def test_om_fi_ekv2023_discovery_sql_is_safe() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]
    # Native ValidateSourceControlledSql rejects any semicolon and blocked tokens.
    assert ";" not in discover_sql.rstrip().rstrip(";")
    assert not set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower())) & BLOCKED_TOKENS

    rows = _discovery_rows()
    assert set(rows) == set(MEMBERS)
    for table_id, (_name, reader, path, layer, reader_options) in rows.items():
        assert reader == "sql"
        assert layer is None and reader_options is None
        assert ";" not in path
        assert not set(re.findall(r"[A-Za-z0-9_]+", path.lower())) & BLOCKED_TOKENS
        assert f"read_csv('{BASE_URL}{MEMBERS[table_id]}', delim = chr(59)" in path
        assert "encoding = 'latin-1'" in path


def test_om_fi_ekv2023_facade_sql_on_fixture(tmp_path: Path) -> None:
    rows = _discovery_rows()
    fixtures = _write_fixtures(tmp_path)
    tables = _tables()
    con = duckdb.connect()
    results = {}
    for table_id, row in rows.items():
        sql = row[2].replace(BASE_URL + MEMBERS[table_id], str(fixtures[table_id]))
        described = con.execute(f"DESCRIBE {sql}").fetchall()
        assert [c[0] for c in described] == list(tables[table_id]["columns_hint"])
        results[table_id] = dict(zip([c[0] for c in described], con.execute(sql).fetchone()))

    party = results["party_results"]
    assert (party["area_type"], party["party_abbr_en"], party["party_name_en"]) == ("M", "NCP", "National Coalition Party")
    assert (party["total_votes"], party["vote_share_pct"], party["seats"]) == (644555, 20.8, 48)
    assert (party["seats_2019"], party["seats_change_vs_2019"], party["share_change_pp_vs_kv2021"]) == (38, 10, -0.5)
    assert party["electoral_alliance_fi"] is None
    assert party["last_updated"] == datetime(2023, 5, 15, 10, 13, 42)

    cand = results["candidate_results"]
    assert (cand["first_name"], cand["last_name"], cand["gender"], cand["age"]) == ("Riikka", "Purra", "F", 45)
    assert (cand["candidate_number"], cand["total_votes"], cand["vote_share_pct"]) == (338, 42594, 7.5)
    assert (cand["elected_status"], cand["comparative_index"], cand["final_position"]) == ("elected", 102689.0, 3)
    assert (cand["is_incumbent_mp"], cand["is_incumbent_mep"]) == (True, False)
    assert cand["residence_municipality_fi"] == "Kirkkonummi"

    area = results["area_results"]
    assert (area["area_name_fi"], area["eligible_voters"], area["voters"]) == ("Koko maa", 4540437, 3110038)
    assert (area["turnout_pct"], area["turnout_in_finland_pct"], area["turnout_abroad_pct"]) == (68.5, 72.0, 12.2)
    assert (area["valid_votes"], area["void_votes"], area["seats_to_fill"]) == (3095604, 14434, 200)
    assert (area["turnout_in_finland_pct_2019"], area["valid_votes_2019"]) == (72.1, 3081916)


def test_om_fi_ekv2023_tables_have_hints_and_matching_validation_pairs() -> None:
    for table_id, table in _tables().items():
        ref = f"{NAMESPACE}.{table_id}"
        assert table["ref"] == ref
        assert table["rows_basis"] == "full"
        warnings = "\n".join(table["warnings"])
        assert "area_type" in warnings
        assert "free of charge" in warnings

        (validation,) = table["validations"]
        assert validation["id"] == ref
        assert validation["release"] == "ekv2023"
        assert validation["compare"] == "exact"
        direct_sql, odd_sql = validation["direct_sql"], validation["odd_sql"]
        assert BASE_URL + MEMBERS[table_id] in direct_sql
        assert f"FROM {ref}\n" in odd_sql
        assert "read_" not in odd_sql
        assert direct_sql.split("ORDER BY ")[-1] == odd_sql.split("ORDER BY ")[-1]

    assert "GDPR" in "\n".join(_tables()["candidate_results"]["warnings"])
