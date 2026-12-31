from __future__ import annotations

import re
from pathlib import Path

import duckdb

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "izbori_hr.sabor2024"
NAMESPACE = "odd.izbori_hr_sabor2024.latest"
TABLE_IDS = ["polling_station_results", "list_votes", "candidate_votes"]
BLOCKED_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
    "getvariable", "current_setting", "duckdb_settings", "duckdb_secrets",
}
LEADING = [
    "Rbr IJ", "Naziv izborne jedinice", "Rbr.županije", "Županija", "Oznaka Gr/Op/Dr", "Grad/općina/država",
    "Rbr BM", "Naziv BM", "Lokacija BM", "Adresa BM", "Ukupno birača", "Glasovalo birača",
    "Glasovalo birača (po listićima)", "Važeći listići", "Nevažeći listići",
]
CONSTITUENCY_11_LIST_SIZES = [14, 9, 6, 6, 14, 9, 14, 7]


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _paths() -> dict[str, str]:
    discover_sql = _source()["discovery"]["discover_sql"]
    rows = duckdb.connect().execute(discover_sql.rstrip().rstrip(";")).fetchall()
    assert {reader for _name, reader, _path in rows} == {"sql"}
    return {name: path for name, _reader, path in rows}


def _csv(constituency: int, list_sizes: list[int], station: list[str]) -> str:
    """A CSV member in the DIP layout: list n gets n * 100 votes, its candidate c gets c."""
    header, votes = list(LEADING), []
    for n, size in enumerate(list_sizes, start=1):
        header += [f"LIST {n}"] + [f"CANDIDATE {n}.{c}" for c in range(1, size + 1)]
        votes += [str(n * 100)] + [str(c) for c in range(1, size + 1)]
    counts = ["900", "310", "309", "300", "9"]
    return ";".join(header) + "\n" + ";".join([f"{constituency:03d}", "X", *station, *counts, *votes]) + "\n"


def _run(tmp_path: Path, table_id: str) -> list[dict]:
    """Run a facade query with its remote reader pointed at local UTF-8 fixtures."""
    (tmp_path / "02_01_rezultati.csv").write_text(
        _csv(1, [14, 14], ["1", "ZAGREBAČKA ŽUPANIJA", "grad", "VELIKA GORICA", "001", "A",
                           '"DOM; ""MALA"" DVORANA"', "ULICA 1"]),
        encoding="utf-8",
    )
    (tmp_path / "02_11_rezultati.csv").write_text(
        _csv(11, CONSTITUENCY_11_LIST_SIZES, ["", "", "država", "HRVATSKA", "001", "B", "SUD", "ULICA 2"]),
        encoding="utf-8",
    )
    query, replaced = re.subn(
        r"read_csv\(list_transform\(.*?'\.csv'\),", lambda _m: f"read_csv('{tmp_path}/*.csv',", _paths()[table_id],
        flags=re.DOTALL,
    )
    assert replaced == 1
    query = query.replace("encoding = 'windows-1250', ", "")
    result = duckdb.connect().execute(query)
    names = [column[0] for column in result.description]
    return [dict(zip(names, row)) for row in result.fetchall()]


def test_sabor2024_source_metadata() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["license_url"] == "https://data.gov.hr/otvorena-dozvola"
    assert "Izvor: Državno izborno povjerenstvo Republike Hrvatske" in source["attribution"]
    assert source["requirements"]["duckdb_extensions"] == [
        "httpfs", {"name": "zipfs", "repository": "community"}, "encodings",
    ]
    assert source["discovery"]["namespace"] == NAMESPACE
    assert [table["id"] for table in source["tables"]] == TABLE_IDS
    for table in source["tables"]:
        ref = f"{NAMESPACE}.{table['id']}"
        (validation,) = table["validations"]
        assert table["ref"] == validation["id"] == ref
        assert f"FROM {ref}\n" in validation["odd_sql"]
        assert "read_csv(" in validation["direct_sql"]


def test_sabor2024_discovery_sql_is_safe() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]
    assert discover_sql.count(";") == 1
    assert not set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower())) & BLOCKED_TOKENS

    paths = _paths()
    assert list(paths) == TABLE_IDS
    for path in paths.values():
        assert ";" not in path
        assert len(duckdb.connect().extract_statements(path)) == 1


def test_sabor2024_reads_all_31_members() -> None:
    match = re.search(r"read_csv\((list_transform\(.*?'\.csv'\)),", _paths()["list_votes"], re.DOTALL)
    assert match is not None
    members = duckdb.connect().execute(f"SELECT {match.group(1)}").fetchone()[0]
    names = [member.rsplit("/", 1)[1] for member in members]
    expected = [f"02_{c:02d}_rezultati{kind}.csv" for c in range(1, 11) for kind in ("", "_inozemstvo", "_posebna")]
    assert names == [*expected, "02_11_rezultati.csv"]


def test_sabor2024_station_columns(tmp_path: Path) -> None:
    first, second = sorted(_run(tmp_path, "polling_station_results"), key=lambda row: row["constituency"])
    assert first["location"] == 'DOM; "MALA" DVORANA'
    assert (first["county_code"], first["station_no"], first["station_type"]) == (1, "001", "regular")
    assert (first["registered"], first["voted"], first["ballots"]) == (900, 310, 309)
    assert (first["valid_ballots"], first["invalid_ballots"]) == (300, 9)
    assert (second["constituency"], second["county_code"], second["county"]) == (11, None, None)

    hints = {table["id"]: table["columns_hint"] for table in _source()["tables"]}
    assert list(first) == list(hints["polling_station_results"])


def test_sabor2024_separates_lists_from_candidates(tmp_path: Path) -> None:
    sizes = {1: [14, 14], 11: CONSTITUENCY_11_LIST_SIZES}
    hints = {table["id"]: table["columns_hint"] for table in _source()["tables"]}

    lists = _run(tmp_path, "list_votes")
    assert list(lists[0]) == list(hints["list_votes"])
    assert {(row["constituency"], row["list_no"], row["list_name"], row["votes"]) for row in lists} == {
        (c, n, f"LIST {n}", n * 100) for c in sizes for n in range(1, len(sizes[c]) + 1)
    }

    candidates = _run(tmp_path, "candidate_votes")
    assert list(candidates[0]) == list(hints["candidate_votes"])
    assert len(candidates) == sum(map(sum, sizes.values()))
    for row in candidates:
        n, c = row["list_no"], row["candidate_no"]
        assert (row["list_name"], row["candidate_name"], row["votes"]) == (f"LIST {n}", f"CANDIDATE {n}.{c}", c)
        assert c <= sizes[row["constituency"]][n - 1]
