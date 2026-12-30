from __future__ import annotations

import re
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import duckdb

from odd.registry import load_registry


SOURCE_ID = "ssb.statbank.local-elections"
NAMESPACE = "odd.ssb_statbank.latest"
# table id -> (SSB table, data requests per read, name requests per read)
TABLES = {
    "municipal_party_votes": ("01180", 3, 2),
    "county_party_votes": ("01181", 1, 2),
    "municipal_councillors": ("01182", 1, 2),
    "municipal_turnout": ("09475", 1, 1),
}
SSB_MAX_CELLS = 800_000
# Words the native source SQL policy rejects, also inside string literals.
BLOCKED_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
}  # fmt: skip
AREA_NAMES = (
    '"Region - region","PolitParti - political parties","Tid - every 4th year","N - N"\n'
    '"0301 - 0301 Oslo - Oslove","01 - Labour Party","2023 - 2023",1\n'
    '"2030 - 2030 Sør-Varanger (-2019)","01 - Labour Party","2023 - 2023",0\n'
    '"2028u - 2028u Vardø landsogn (-1954)","01 - Labour Party","2023 - 2023",0\n'
)
PARTY_NAMES = (
    '"Region - region","PolitParti - political parties","Tid - every 4th year","N - N"\n'
    '"0301 - 0301 Oslo - Oslove","01 - Labour Party","2023 - 2023",1\n'
    '"0301 - 0301 Oslo - Oslove","12 - The Liberal People\'s Party","2023 - 2023",0\n'
    '"0301 - 0301 Oslo - Oslove","90d - Fellesliste Høyre","2023 - 2023",0\n'
)


def _source() -> dict:
    registry = load_registry(Path("registry/sources.yml"))
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _tables() -> dict[str, dict]:
    return {table["id"]: table for table in _source()["tables"]}


def _facades() -> dict[str, str]:
    rows = duckdb.connect().execute(_source()["discovery"]["discover_sql"]).fetchall()
    assert [reader for _, reader, _ in rows] == ["sql"] * len(TABLES)
    return {name: sql for name, _, sql in rows}


def _urls(sql: str) -> tuple[list[str], list[str]]:
    """The (data, name) request URLs in the SQL."""
    urls = re.findall(r"'(https://[^']+)'", sql)
    names = [url for url in urls if "outputFormatParams=UseCodesAndTexts&" in url]
    return [url for url in urls if url not in names], names


def _selection(url: str) -> dict[str, str]:
    query = parse_qs(urlsplit(url).query)
    return {key[len("valueCodes[") : -1]: value for key, [value] in query.items() if key.startswith("valueCodes[")}


def _run_offline(tmp_path: Path, table_id: str, data: list[str], names: list[str]) -> list[tuple]:
    """Run the real facade SQL with every request replaced by a local latin-1 file."""
    sql = _facades()[table_id]
    data_urls, name_urls = _urls(sql)
    for index, (url, text) in enumerate(zip([*data_urls, *name_urls], [*data, *names], strict=True)):
        path = tmp_path / f"{table_id}_{index}.csv"
        path.write_bytes(text.replace("\n", "\r\n").encode("latin-1"))
        sql = sql.replace(f"'{url}'", f"'{path}'")
    result = duckdb.connect().execute(f"SELECT * FROM ({sql}) ORDER BY ALL")
    assert [column[0] for column in result.description] == list(_tables()[table_id]["columns_hint"])
    return result.fetchall()


def test_ssb_local_elections_is_a_cc_by_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["categories"] == ["elections"]
    assert source["geography"] == [{"level": "country", "code": "NO"}]
    assert source["license_url"] == "https://www.ssb.no/en/diverse/lisens"
    assert "CC BY 4.0" in source["attribution"]
    assert all(ssb_table in source["attribution"] for ssb_table, _, _ in TABLES.values())
    assert source["discovery"]["namespace"] == NAMESPACE
    # Range reads of one table would pass the limit of 40 requests per minute.
    assert source["discovery"]["force_download"] is True
    assert {table["id"]: table["ref"] for table in source["tables"]} == {
        table_id: f"{NAMESPACE}.{table_id}" for table_id in TABLES
    }


def test_ssb_local_elections_refs_do_not_clash_with_other_ssb_sources() -> None:
    refs = [
        table["ref"]
        for source in load_registry(Path("registry/sources.yml"))["sources"]
        if source.get("discovery", {}).get("namespace") == NAMESPACE
        for table in source["tables"]
    ]
    assert len(refs) == len(set(refs))


def test_ssb_local_elections_facades_request_the_whole_table() -> None:
    discover_sql = _source()["discovery"]["discover_sql"].rstrip().removesuffix(";")
    assert ";" not in discover_sql
    assert not set(re.findall(r"[a-z0-9_]+", discover_sql.lower())) & BLOCKED_TOKENS

    facades = _facades()
    assert list(facades) == list(TABLES)
    for table_id, sql in facades.items():
        ssb_table, data_requests, name_requests = TABLES[table_id]
        data, names = _urls(sql)
        assert (len(data), len(names)) == (data_requests, name_requests)
        for url in [*data, *names]:
            assert f"/api/pxwebapi/v2/tables/{ssb_table}/data?" in url
            # A literal * makes DuckDB treat the URL as a glob.
            assert not set(url) & set("*[]")
        for url in data:
            narrowed = {key for key, value in _selection(url).items() if value != "*"}
            assert narrowed == ({"Tid"} if table_id == "municipal_party_votes" else set())


def test_ssb_local_elections_splits_municipal_votes_below_the_cell_cap() -> None:
    data, _ = _urls(_facades()["municipal_party_votes"])
    first, middle, last = (_selection(url)["Tid"] for url in data)
    elections = [1945, *range(1947, 2024, 4)]

    assert (first, last) == ("to(1967)", "from(1999)")
    parts = [
        [year for year in elections if year <= 1967],
        [int(year) for year in middle.split(",")],
        [year for year in elections if year >= 1999],
    ]
    assert sorted(sum(parts, [])) == elections
    cells_per_election = 1232 * 61
    assert cells_per_election * len(elections) > SSB_MAX_CELLS
    assert all(cells_per_election * len(part) < SSB_MAX_CELLS for part in parts)
    # The open range has room for three more elections (2035).
    assert cells_per_election * (len(parts[2]) + 3) < SSB_MAX_CELLS


def test_ssb_local_elections_party_votes_name_areas_and_parties(tmp_path: Path) -> None:
    header = '"Region","PolitParti","Tid","Godkjente1"\n'
    rows = _run_offline(
        tmp_path,
        "municipal_party_votes",
        [
            header + '"2028u","90d","1951",12\n',
            header + '"2030","12","1991",0\n',
            header + '"0301","01","2023",66804\n',
        ],
        [AREA_NAMES, PARTY_NAMES],
    )

    assert rows == [
        ("0301", "Oslo - Oslove", "01", "Labour Party", 2023, 66804),
        ("2028u", "Vardø landsogn (-1954)", "90d", "Fellesliste Høyre", 1951, 12),
        ("2030", "Sør-Varanger (-2019)", "12", "The Liberal People's Party", 1991, 0),
    ]


def test_ssb_local_elections_councillors_label_the_sex(tmp_path: Path) -> None:
    def with_sex(names: str) -> str:
        return names.replace('"PolitParti - ', '"Kjonn - sex","PolitParti - ').replace(
            '","01 - ', '","1 - Males","01 - '
        ).replace('","12 - ', '","1 - Males","12 - ').replace('","90d - ', '","1 - Males","90d - ')

    rows = _run_offline(
        tmp_path,
        "municipal_councillors",
        ['"Region","Kjonn","PolitParti","Tid","Valgte1"\n"0301","1","01","2023",5\n"0301","2","01","2023",6\n'],
        [with_sex(AREA_NAMES), with_sex(PARTY_NAMES)],
    )

    assert rows == [
        ("0301", "Oslo - Oslove", "1", "male", "01", "Labour Party", 2023, 5),
        ("0301", "Oslo - Oslove", "2", "female", "01", "Labour Party", 2023, 6),
    ]


def test_ssb_local_elections_turnout_reads_missing_figures_as_null(tmp_path: Path) -> None:
    rows = _run_offline(
        tmp_path,
        "municipal_turnout",
        [
            '"Region","Tid","AvgitteStemmer","Forkastede","Godkjente","Rettede","Blanke","DeltaProsent","Forhand","ForhandProsent"\n'
            '"0","2007",2212554,2815,2209739,885299,..,61.2,373524,16.7\n'
            '"01","1955",...,...,...,...,...,...,..,..\n'
            '"0301","2023",366133,1279,364854,1,2469,64.2,1,49.1\n'
            '"2030","2023",.,.,.,.,.,.,.,.\n'
        ],
        [
            '"Region - region","Tid - every 4th year","AvgitteStemmer - Votes cast"\n'
            '"0 - 0 The whole country","2023 - 2023",2711460\n'
            '"01 - 01 Østfold (-2019)","2023 - 2023",.\n'
            '"0301 - 0301 Oslo - Oslove","2023 - 2023",366133\n'
            '"2030 - 2030 Sør-Varanger (-2019)","2023 - 2023",.\n'
        ],
    )

    assert rows == [
        ("0", "The whole country", "country", 2007, 2212554, 2815, 2209739, 885299, None, 61.2, 373524, 16.7),
        ("01", "Østfold (-2019)", "county", 1955, *[None] * 8),
        ("0301", "Oslo - Oslove", "municipality", 2023, 366133, 1279, 364854, 1, 2469, 64.2, 1, 49.1),
        ("2030", "Sør-Varanger (-2019)", "municipality", 2023, *[None] * 8),
    ]


def test_ssb_local_elections_validation_pairs_select_the_same_slice() -> None:
    for table_id, table in _tables().items():
        [validation] = table["validations"]
        direct_sql, odd_sql = validation["direct_sql"], validation["odd_sql"]

        assert validation["id"] == table["ref"]
        assert validation["compare"] == "exact"
        assert f"FROM {table['ref']}\n" in odd_sql
        [url], names = _urls(direct_sql)
        assert names == []
        assert f"/{TABLES[table_id][0]}/data?" in url
        selection = _selection(url)
        assert selection.pop("ContentsCode") == "*"
        rows = 1
        for dimension, codes in selection.items():
            values = codes.split(",")
            rows *= len(values)
            quoted = values if dimension == "Tid" else [f"'{value}'" for value in values]
            assert f"IN ({', '.join(quoted)})" in odd_sql
        assert validation["limit"] == rows
        assert direct_sql[direct_sql.index("ORDER BY") :] == odd_sql[odd_sql.index("ORDER BY") :]


def test_ssb_local_elections_warns_about_zeros_codes_and_breaks() -> None:
    traps = {
        "municipal_party_votes": ("Filter valid_votes > 0", "no row for the whole country", "'71' (Bondepartiet)", "800,000 cells"),
        "county_party_votes": ("Filter valid_votes > 0", "Oslo ('0301') is 0 in every year", "code '99' here"),
        "municipal_councillors": ("Filter elected > 0", "no row for both sexes", "Compare shares"),
        "municipal_turnout": ("Filter area_level", "Break in 2019", "Never average turnout_pct"),
    }
    for table_id, table in _tables().items():
        warnings = "\n".join(table["warnings"])
        assert table["rows_estimate"] > 0
        assert "Municipality codes change with mergers" in warnings
        for trap in traps[table_id]:
            assert trap in warnings
