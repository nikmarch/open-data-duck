from __future__ import annotations

import itertools
import re
from pathlib import Path

import duckdb
import pytest

from odd.registry import load_registry

SOURCE_ID = "bfs_ch.national-council-elections"
NAMESPACE = "odd.bfs_ch_national_council_elections.latest"
FILE_URL = "https://www.pxweb.bfs.admin.ch/DownloadFile.aspx?file="
# table id -> (PX file, its encoding)
TABLES = {
    "party_results_municipality": ("px-x-1702020000_105", "latin-1"),
    "party_results_canton": ("px-x-1702020000_104", "latin-1"),
    "turnout_municipality": ("px-x-1702020000_101", "utf-8"),
    "candidates_seats": ("px-x-1702020000_103", "latin-1"),
}
YEARS = {"2023": "2023", "1971": "1971"}
PARTIES = {"1": "FDP", "13": "Grüne", "35": "Übrige"}
CANTONS = {"CH": "Schweiz", "ZH": "Zürich"}
PLACES = {
    "000112": ">> Bezirk Zürich",
    "0261": "......Zürich",
    "009010": ">> ZH-Ausland-CH",
    "9010": "......ZH-Ausland-CH",
    "9012": "......ZH-Anderes",
    "000241": ">> Arrondissement administratif J",
    "0408": "......Hellsau (Gemeinsame Urne, Standort: Höchstetten                )",
}
# Words the native source SQL policy rejects, also inside string literals.
BLOCKED_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
}  # fmt: skip


def _source() -> dict:
    registry = load_registry(Path("registry/sources.yml"))
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _tables() -> dict[str, dict]:
    return {table["id"]: table for table in _source()["tables"]}


def _facades() -> dict[str, str]:
    rows = duckdb.connect().execute(_source()["discovery"]["discover_sql"]).fetchall()
    assert [(row[0], row[1]) for row in rows] == [(name, "sql") for name in TABLES]
    return {row[0]: row[2] for row in rows}


def _run_offline(tmp_path: Path, table_id: str, dimensions: dict[str, dict[str, str]], width: int) -> dict[tuple, tuple]:
    """Run the real facade SQL on a small PX file. Cell n holds the number n; the last cell is '...'."""
    file, encoding = TABLES[table_id]
    header = ['CHARSET="ANSI"', 'TITLE="Wahlen; seit 1971"']
    for keyword in ("VALUES", "CODES"):
        for name, labels in dimensions.items():
            items = [f'"{item}"' for item in (labels.values() if keyword == "VALUES" else labels)]
            # Long lists wrap, and each keyword is repeated in French.
            header.append(f'{keyword}("{name}")=' + ",\r\n".join(items))
            header.append(f'{keyword}[fr]("{name}")="falsch"')
    rows = len(list(itertools.product(*dimensions.values())))
    cells = [str(n) for n in range(rows * width)]
    cells[-1] = '"..."'
    lines = [" ".join(cells[n * width : (n + 1) * width]) for n in range(rows)]
    path = tmp_path / "table.px"
    path.write_bytes((";\r\n".join(header) + ";\r\nDATA=\r\n" + " \r\n".join(lines) + "; \r\n").encode(encoding))

    sql = _facades()[table_id].replace(FILE_URL + file, str(path))
    assert "https://" not in sql
    result = duckdb.connect().sql(sql)
    hints = _tables()[table_id]["columns_hint"]
    assert result.columns == list(hints)
    for name, column_type in zip(result.columns, result.types, strict=True):
        assert f"({column_type}" in hints[name]
    fetched = result.fetchall()
    # A filter is pushed below the label join, where it also meets codes such as 'CH'.
    keys = [name for name in ("year", "party_code") if name in result.columns]
    condition = " AND ".join(f"{name} = {fetched[0][result.columns.index(name)]}" for name in keys)
    assert 0 < len(duckdb.connect().execute(f"SELECT * FROM ({sql}) WHERE {condition}").fetchall()) < rows
    assert len(fetched) == rows
    # Put the rows back in file order by their first measure.
    ordered = sorted(fetched, key=lambda row: row[-width])
    return {row[:-width]: row[-width:] for row in ordered}


def _numbers(rows: int, width: int) -> list[tuple]:
    numbers: list[list] = [list(range(n * width, (n + 1) * width)) for n in range(rows)]
    numbers[-1][-1] = None
    return [tuple(row) for row in numbers]


def test_bfs_ch_national_council_elections_is_an_attributed_file_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["categories"] == ["elections"]
    assert source["geography"] == [{"level": "country", "code": "CH"}]
    assert source["license_url"] == "https://opendata.swiss/en/terms-of-use#terms_by"
    assert all(file in source["attribution"] for file, _ in TABLES.values())
    assert source["discovery"]["namespace"] == NAMESPACE
    assert source["discovery"]["force_download"] is True
    assert [table["ref"] for table in source["tables"]] == [f"{NAMESPACE}.{name}" for name in TABLES]


def test_bfs_ch_national_council_elections_facades_read_one_file_each() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]
    assert not set(re.findall(r"[a-z0-9_]+", discover_sql.lower())) & BLOCKED_TOKENS
    assert discover_sql.count(";") == 1

    for name, sql in _facades().items():
        file, encoding = TABLES[name]
        assert re.findall(r"https://[^']+", sql) == [FILE_URL + file]
        assert f"encoding = '{encoding}'" in sql
        assert not re.search(r"@\w+@", sql)


def test_bfs_ch_party_results_municipality_keys_come_from_the_line_number(tmp_path: Path) -> None:
    dimensions = {"Bezirk (>>) / Gemeinde (......)": PLACES, "Jahr": YEARS, "Partei": PARTIES}
    rows = _run_offline(tmp_path, "party_results_municipality", dimensions, 2)

    areas = [
        ("000112", "Bezirk Zürich", "district", "ZH"),
        ("0261", "Zürich", "municipality", "ZH"),
        ("009010", "ZH-Ausland-CH", "district", "ZH"),
        ("9010", "ZH-Ausland-CH", "municipality", "ZH"),
        ("9012", "ZH-Anderes", "municipality", "ZH"),
        ("000241", "Arrondissement administratif J", "district", "BE"),
        ("0408", "Hellsau (Gemeinsame Urne, Standort: Höchstetten)", "municipality", "BE"),
    ]
    parties = [(1, "FDP"), (13, "Grüne"), (35, "Übrige")]
    assert list(rows) == [(*area, year, *party) for area in areas for year in (2023, 1971) for party in parties]
    assert list(rows.values()) == _numbers(42, 2)


def test_bfs_ch_party_results_canton_keys_come_from_the_line_number(tmp_path: Path) -> None:
    rows = _run_offline(tmp_path, "party_results_canton", {"Kanton": CANTONS, "Jahr": YEARS, "Partei": PARTIES}, 3)

    parties = [(1, "FDP"), (13, "Grüne"), (35, "Übrige")]
    assert list(rows) == [(*canton, year, *party) for canton in CANTONS.items() for year in (2023, 1971) for party in parties]
    assert list(rows.values()) == _numbers(12, 3)


def test_bfs_ch_turnout_covers_four_area_levels(tmp_path: Path) -> None:
    areas = {"CH": "Schweiz", "ZH": "Zürich", "000112": ">> Bezirk Zürich", "0261": "......Zürich"}
    dimensions = {"Kanton (-) / Bezirk (>>) / Gemeinde (......)": areas, "Jahr": YEARS}
    rows = _run_offline(tmp_path, "turnout_municipality", dimensions, 18)

    expected = [
        ("CH", "Schweiz", "country", None),
        ("ZH", "Zürich", "canton", "ZH"),
        ("000112", "Bezirk Zürich", "district", "ZH"),
        ("0261", "Zürich", "municipality", "ZH"),
    ]
    assert list(rows) == [(*area, year) for area in expected for year in (2023, 1971)]
    assert list(rows.values()) == _numbers(8, 18)


def test_bfs_ch_candidates_seats_splits_by_sex(tmp_path: Path) -> None:
    parties = {"0": "Parteien - Total", "1": "FDP"}
    dimensions = {"Kanton": CANTONS, "Jahr": YEARS, "Partei": parties, "Geschlecht": {"Z": "Geschlecht - Total", "M": "Mann", "F": "Frau"}}
    rows = _run_offline(tmp_path, "candidates_seats", dimensions, 3)

    assert list(rows) == [
        (*canton, year, *party, sex)
        for canton in CANTONS.items()
        for year in (2023, 1971)
        for party in ((0, "Parteien - Total"), (1, "FDP"))
        for sex in ("total", "men", "women")
    ]
    assert list(rows.values()) == _numbers(24, 3)


@pytest.mark.parametrize("table_id", TABLES)
def test_bfs_ch_national_council_elections_controls_read_raw_lines(table_id: str) -> None:
    table = _tables()[table_id]
    [validation] = table["validations"]
    direct_sql, odd_sql = validation["direct_sql"], validation["odd_sql"]

    assert validation["id"] == table["ref"]
    assert validation["compare"] == "exact"
    assert f"FROM {table['ref']}\n" in odd_sql
    assert re.findall(r"https://[^']+", direct_sql) == [FILE_URL + TABLES[table_id][0]]
    # The control picks lines by a fixed number; it does not repeat the facade's label parsing.
    assert "regexp" not in direct_sql
    assert len(re.findall(r"\(\d+, '", direct_sql)) == validation["limit"]
    assert direct_sql[direct_sql.index("ORDER BY") :] == odd_sql[odd_sql.index("ORDER BY") :]


def test_bfs_ch_national_council_elections_warns_about_its_traps() -> None:
    tables = _tables()
    warnings = {name: "\n".join(table["warnings"]) for name, table in tables.items()}
    for name, text in warnings.items():
        assert tables[name]["rows_estimate"] > 0
        assert "downloads the whole file" in text
    for name in ("party_results_municipality", "turnout_municipality"):
        assert "Filter one area_level" in warnings[name]
        assert "changed canton" in warnings[name]
    for name in ("party_results_municipality", "party_results_canton"):
        assert "Party votes are not voters" in warnings[name]
        assert "Mitte (34) exists only in 2023" in warnings[name]
    assert "SD is 14 (here 15" in warnings["party_results_municipality"]
    assert "not_elected -1" in warnings["candidates_seats"]
