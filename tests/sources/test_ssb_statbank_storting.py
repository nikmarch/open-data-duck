from __future__ import annotations

import json
import re
from pathlib import Path

import duckdb

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "ssb.statbank.storting"
NAMESPACE = "odd.ssb_statbank.latest"
API = "https://data.ssb.no/api/pxwebapi/v2/tables/"
CSV_URLS = {
    "party_votes_municipality": (
        API + "08092/data?lang=en&outputFormat=csv&outputFormatParams=UseCodes"
        "&valueCodes%5BRegion%5D=%2A&valueCodes%5BPolitParti%5D=%2A&valueCodes%5BContentsCode%5D=Godkjente1"
        "&valueCodes%5BTid%5D=top(7)&stub=Region,PolitParti,Tid&heading=ContentsCode"
    ),
    "party_votes_district": (
        API + "08092/data?lang=en&outputFormat=csv&outputFormatParams=UseCodes"
        "&codelist%5BRegion%5D=vs_ValgdistrikterMedBergen&valueCodes%5BRegion%5D=%2A&valueCodes%5BPolitParti%5D=%2A"
        "&valueCodes%5BContentsCode%5D=Godkjente1,GodkjenteProsent&valueCodes%5BTid%5D=%2A"
        "&stub=Region,PolitParti,Tid&heading=ContentsCode"
    ),
    "votes_by_validity": (
        API + "11691/data?lang=en&outputFormat=csv&outputFormatParams=UseCodes"
        "&valueCodes%5BRegion%5D=%2A&valueCodes%5BStemmeGyldigNyn%5D=%2A&valueCodes%5BStemmeTidspktNyn%5D=%2A"
        "&valueCodes%5BContentsCode%5D=Royster&valueCodes%5BTid%5D=%2A"
        "&stub=Region,StemmeGyldigNyn,StemmeTidspktNyn,Tid&heading=ContentsCode"
    ),
    "turnout_municipality": (
        API + "08243/data?lang=en&outputFormat=csv&outputFormatParams=UseCodes"
        "&valueCodes%5BRegion%5D=%2A&valueCodes%5BContentsCode%5D=ValgSProsent&valueCodes%5BTid%5D=%2A"
        "&stub=Region,Tid&heading=ContentsCode"
    ),
    "elected_representatives": (
        API + "08219/data?lang=en&outputFormat=csv&outputFormatParams=UseCodes"
        "&valueCodes%5BRegion%5D=%2A&valueCodes%5BKjonn%5D=%2A&valueCodes%5BPolitParti%5D=%2A"
        "&valueCodes%5BContentsCode%5D=Valgte1&valueCodes%5BTid%5D=%2A"
        "&stub=Region,Kjonn,PolitParti,Tid&heading=ContentsCode"
    ),
}
COLUMNS = {
    "party_votes_municipality": {"Region": "VARCHAR", "PolitParti": "VARCHAR", "Tid": "VARCHAR", "Godkjente1": "BIGINT"},
    "party_votes_district": {
        "Region": "VARCHAR", "PolitParti": "VARCHAR", "Tid": "VARCHAR", "Godkjente1": "BIGINT", "GodkjenteProsent": "DOUBLE",
    },
    "votes_by_validity": {
        "Region": "VARCHAR", "StemmeGyldigNyn": "VARCHAR", "StemmeTidspktNyn": "VARCHAR", "Tid": "VARCHAR", "Royster": "BIGINT",
    },
    "turnout_municipality": {"Region": "VARCHAR", "Tid": "VARCHAR", "ValgSProsent": "DOUBLE"},
    "elected_representatives": {
        "Region": "VARCHAR", "Kjonn": "VARCHAR", "PolitParti": "VARCHAR", "Tid": "VARCHAR", "Valgte1": "BIGINT",
    },
}
NULLSTR = ["..", ".", ":"]
BLOCKED_SOURCE_SQL_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
    "getvariable", "current_setting", "duckdb_settings", "duckdb_secrets",
}


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _tables() -> dict[str, dict]:
    return {table["id"]: table for table in _source()["tables"]}


def _after_from(sql: str) -> str:
    """Return the clauses after the FROM target (WHERE / ORDER BY / LIMIT)."""
    match = re.search(r"\nWHERE ", sql)
    assert match is not None
    return sql[match.start() :]


def test_ssb_storting_is_a_cc_by_latest_csv_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["license_url"] == "https://www.ssb.no/en/diverse/lisens"
    assert "Statistics Norway" in source["authority"]
    for table_number in ("08092", "08243", "11691", "08219"):
        assert table_number in source["attribution"]
    assert "CC BY 4.0" in source["attribution"]
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["release"]["latest"]["url"] == "https://www.ssb.no/en/valg/stortingsvalg/statistikk/stortingsvalet"
    assert source["release"]["latest"]["source_release"] == "2025-11-27"
    assert source["discovery"]["namespace"] == NAMESPACE
    assert list(_tables()) == list(CSV_URLS)


def test_ssb_storting_urls_are_percent_encoded_and_under_the_cell_cap() -> None:
    for table_id, url in CSV_URLS.items():
        # A literal * or [ makes DuckDB treat the HTTP URL as a glob.
        assert "*" not in url and "[" not in url and "]" not in url
        assert "outputFormatParams=UseCodes" in url
        assert "heading=ContentsCode" in url
    # 08092 is 4.5 M cells against the 800,000 cap: seven elections of one
    # measure (750,288 cells) for municipalities, the district codelist for 1945-.
    assert "valueCodes%5BTid%5D=top(7)" in CSV_URLS["party_votes_municipality"]
    assert "valueCodes%5BContentsCode%5D=Godkjente1&" in CSV_URLS["party_votes_municipality"]
    assert "codelist%5BRegion%5D=vs_ValgdistrikterMedBergen" in CSV_URLS["party_votes_district"]
    assert "Godkjente1,GodkjenteProsent" in CSV_URLS["party_votes_district"]
    for table_id in ("party_votes_district", "votes_by_validity", "turnout_municipality", "elected_representatives"):
        assert "valueCodes%5BTid%5D=%2A" in CSV_URLS[table_id]


def test_ssb_storting_discovery_rows_are_safe_and_typed() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]

    tokens = set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower()))
    assert not tokens & BLOCKED_SOURCE_SQL_TOKENS
    assert discover_sql.count(";") == 1

    rows = duckdb.connect().execute(discover_sql.rstrip().rstrip(";")).fetchall()
    assert [row[0] for row in rows] == list(CSV_URLS)
    for name, reader, path, layer, reader_options in rows:
        assert (reader, path, layer) == ("read_csv", CSV_URLS[name], None)
        assert json.loads(reader_options) == {"header": True, "nullstr": NULLSTR, "columns": COLUMNS[name]}


def test_ssb_storting_tables_have_matching_validation_pairs() -> None:
    for table_id, table in _tables().items():
        assert table["ref"] == f"{NAMESPACE}.{table_id}"
        assert table["rows_as_of"] == "2026-12-19"
        assert set(table["columns_hint"]) == set(COLUMNS[table_id])
        (validation,) = table["validations"]
        assert validation["id"] == table["ref"]
        assert validation["release"] == "latest"
        assert validation["compare"] == "exact"
        assert validation["limit"] >= 2
        direct_sql, odd_sql = validation["direct_sql"], validation["odd_sql"]
        assert f"'{CSV_URLS[table_id]}'" in direct_sql
        assert "nullstr = ['..', '.', ':']" in direct_sql
        for column, column_type in COLUMNS[table_id].items():
            assert f"'{column}': '{column_type}'" in direct_sql
        assert f"FROM {table['ref']}\n" in odd_sql
        assert "read_csv" not in odd_sql
        assert _after_from(direct_sql) == _after_from(odd_sql)
        assert f"LIMIT {validation['limit']};" in direct_sql
        order_by = ", ".join(validation["order_by"])
        assert f"ORDER BY {order_by}\n" in direct_sql


def test_ssb_storting_municipality_slice_is_a_sample_and_the_rest_full() -> None:
    tables = _tables()
    assert tables["party_votes_municipality"]["rows_basis"] == "sample"
    assert tables["party_votes_municipality"]["rows_estimate"] == 750288
    for table_id, rows in (
        ("party_votes_district", 36540),
        ("votes_by_validity", 155232),
        ("turnout_municipality", 25872),
        ("elected_representatives", 76734),
    ):
        assert tables[table_id]["rows_basis"] == "full"
        assert tables[table_id]["rows_estimate"] == rows


def test_ssb_storting_reader_options_parse_pxweb_null_markers(tmp_path: Path) -> None:
    # SSB writes '.' (not applicable) and ':' (confidential) in numeric cells;
    # with explicit columns a bare '.' would otherwise fail the BIGINT cast.
    csv_path = tmp_path / "08092.csv"
    csv_path.write_bytes(
        b'"Region","PolitParti","Tid","Godkjente1"\r\n'
        b'"0","01","2025",902296\r\n'
        b'"0101","01","2025",.\r\n'
        b'"0119u","92","2001",:\r\n'
    )
    rows = duckdb.connect().execute(
        "SELECT Region, PolitParti, Godkjente1 FROM read_csv(?, header = true, nullstr = ?, columns = ?) ORDER BY Region",
        [str(csv_path), NULLSTR, COLUMNS["party_votes_municipality"]],
    ).fetchall()
    assert rows == [("0", "01", 902296), ("0101", "01", None), ("0119u", "92", None)]

    share_path = tmp_path / "08092_district.csv"
    share_path.write_bytes(
        b'"Region","PolitParti","Tid","Godkjente1","GodkjenteProsent"\r\n'
        b'"v03","01","1945",68670,40.2\r\n'
        b'"v13","01","2025",.,.\r\n'
    )
    rows = duckdb.connect().execute(
        "SELECT Region, Godkjente1, GodkjenteProsent FROM read_csv(?, header = true, nullstr = ?, columns = ?) ORDER BY Region",
        [str(share_path), NULLSTR, COLUMNS["party_votes_district"]],
    ).fetchall()
    assert rows == [("v03", 68670, 40.2), ("v13", None, None)]


def test_ssb_storting_warnings_cover_hierarchy_nulls_codes_and_cap() -> None:
    tables = _tables()

    for table_id, table in tables.items():
        warnings = "\n".join(table["warnings"]).casefold()
        # Every table but the district one carries the national row next to the detail rows.
        if table_id != "party_votes_district":
            assert "never sum across" in warnings, table_id
        assert "%2a" in warnings, table_id
        assert "smoke sample on 2026-12-19" in warnings, table_id

    municipality = "\n".join(tables["party_votes_municipality"]["warnings"]).casefold()
    assert "top(7)" in municipality
    assert "800,000" in municipality
    assert "nullstr" in municipality
    assert "2020 and 2024 reforms" in municipality
    assert "vs_kommunvalg" in municipality
    assert "40 requests per minute" in municipality
    assert "mid-stream" in municipality
    assert "'0'" in tables["party_votes_municipality"]["columns_hint"]["Region"]

    district = "\n".join(tables["party_votes_district"]["warnings"]).casefold()
    assert "no whole-country row" in district
    assert "'v13' bergen" in district

    validity = "\n".join(tables["votes_by_validity"]["warnings"]).casefold()
    assert "'0n', not '0'" in validity
    assert "'0N'" in tables["votes_by_validity"]["columns_hint"]["Region"]

    turnout = "\n".join(tables["turnout_municipality"]["warnings"]).casefold()
    assert "must not be summed or averaged" in turnout

    seats = "\n".join(tables["elected_representatives"]["warnings"]).casefold()
    assert "levelling seats" in seats
    assert "169 in 2025" in seats
