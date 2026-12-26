from __future__ import annotations

import re
from datetime import date, time
from pathlib import Path

import duckdb

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "ppa_ee.offences"
NAMESPACE = "odd.ppa_ee.latest"
BASE_URL = "https://opendata.smit.ee/ppa/csv/"
LICENSE_URL = "https://creativecommons.org/licenses/by-sa/3.0/ee/legalcode"
PREFIXES = {"property_offences": "vara", "public_order_offences": "avalik"}
UPSTREAM_COLUMNS = {
    "property_offences": [
        "JuhtumId", "ToimKpv", "ToimKell", "ToimNadalapaev", "ToimLoppKpv", "ToimLoppKell", "SyndmusLiik",
        "SyndmusTaiendavStatLiik", "SissetungimiseLiik", "Valve", "Seadus", "Paragrahv", "ParagrahvTais", "Loige",
        "Punkt", "RikutudOigusnorm", "Kahjusumma", "KohtLiik", "MaakondNimetus", "ValdLinnNimetus", "KohtNimetus",
        "Lest_X", "Lest_Y", "SoidukLiik", "SoidukMark", "SoidukVlAasta", "SyyteoLiik",
    ],
    "public_order_offences": [
        "JuhtumId", "ToimKpv", "ToimKell", "ToimNadalapaev", "SyndmusLiik", "SyndmusTaiendavStatLiik", "Seadus",
        "Paragrahv", "ParagrahvTais", "Loige", "Kahjusumma", "KohtLiik", "MaakondNimetus", "ValdLinnNimetus",
        "KohtNimetus", "Lest_X", "Lest_Y", "SyyteoLiik",
    ],
}


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _tables() -> dict[str, dict]:
    return {table["id"]: table for table in _source()["tables"]}


def _paths() -> dict[str, str]:
    rows = duckdb.connect().execute(_source()["discovery"]["discover_sql"].rstrip().rstrip(";")).fetchall()
    assert {row[1] for row in rows} == {"sql"}
    return {row[0]: row[2] for row in rows}


def _write_window(path: Path, columns: list[str], rows: list[dict[str, str]]) -> None:
    lines = ["\t".join(f'"{column}"' for column in columns)]
    for row in rows:
        lines.append("\t".join(f'"{row[column]}"' if column in row else "" for column in columns))
    path.write_text("\r\n".join(lines) + "\r\n", encoding="utf-8")


def _read_facade(table_id: str, tmp_path: Path, windows: list[list[dict[str, str]]]) -> list[dict]:
    for number, rows in enumerate(windows, start=1):
        _write_window(tmp_path / f"{PREFIXES[table_id]}_{number}.csv", UPSTREAM_COLUMNS[table_id], rows)
    result = duckdb.connect().execute(_paths()[table_id].replace(BASE_URL, f"{tmp_path}/"))
    names = [column[0] for column in result.description]
    return [dict(zip(names, row)) for row in result.fetchall()]


def test_ppa_ee_is_a_share_alike_estonian_crime_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["license_url"] == LICENSE_URL
    assert "Politsei- ja Piirivalveamet" in source["attribution"]
    assert "CC BY-SA 3.0 EE" in source["attribution"]
    assert source["categories"] == ["crime-justice"]
    assert source["geography"] == [{"level": "country", "code": "EE"}]
    assert source["discovery"]["namespace"] == NAMESPACE
    assert list(_tables()) == list(PREFIXES)


def test_ppa_ee_every_table_carries_the_licence_and_privacy_conditions() -> None:
    for table in _tables().values():
        warnings = "\n".join(table["warnings"])
        assert "Share-alike may apply to derived tables" in warnings
        assert LICENSE_URL in warnings
        assert "Do not try to identify people" in warnings
        assert "not directly comparable with earlier years" in warnings
        assert "Never add the two tables together" in warnings


def test_ppa_ee_facades_read_the_three_windows_of_their_family() -> None:
    paths = _paths()
    assert list(paths) == list(PREFIXES)
    for table_id, path in paths.items():
        assert ";" not in path
        assert re.findall(r"https://[^']+", path) == [f"{BASE_URL}{PREFIXES[table_id]}_{n}.csv" for n in (1, 2, 3)]


def test_ppa_ee_facade_removes_window_overlap_but_keeps_every_offence(tmp_path: Path) -> None:
    def offence(case_id: str, day: str, section: str) -> dict[str, str]:
        return {"JuhtumId": case_id, "ToimKpv": day, "Paragrahv": section}

    # Case b has two offences and sits in both the first and the second window.
    overlap = [offence("b", "2025-05-01", "§ 199."), offence("b", "2025-05-01", "§ 201.")]
    for table_id in PREFIXES:
        rows = _read_facade(
            table_id,
            tmp_path,
            [
                [offence("a", "2026-01-02", "§ 199."), *overlap],
                [*overlap, offence("c", "2024-03-01", "§ 218.")],
                [offence("d", "2016-01-01", "§ 200.")],
            ],
        )
        assert sorted((row["case_id"], row["section"]) for row in rows) == [
            ("a", "§ 199."),
            ("b", "§ 199."),
            ("b", "§ 201."),
            ("c", "§ 218."),
            ("d", "§ 200."),
        ]


def test_ppa_ee_facade_types_and_trims_columns(tmp_path: Path) -> None:
    row = {
        "JuhtumId": "a",
        "ToimKpv": "2026-01-20",
        "ToimKell": "23:55",
        "ToimNadalapaev": "Reede     ",
        "ToimLoppKpv": "2026-01-21",
        "Punkt": "                    ",
        "Lest_X": "6588500-6588999",
        "SoidukVlAasta": "    ",
    }
    (first,) = _read_facade("property_offences", tmp_path, [[row], [], []])

    assert list(first) == list(_tables()["property_offences"]["columns_hint"])
    assert first["committed_date"] == date(2026, 1, 20)
    assert first["committed_time"] == time(23, 55)
    assert first["ended_date"] == date(2026, 1, 21)
    assert first["ended_time"] is None
    assert first["weekday"] == "Reede"
    assert first["point"] is None
    assert first["vehicle_year"] is None
    assert first["lest_x"] == "6588500-6588999"

    (second,) = _read_facade("public_order_offences", tmp_path, [[row], [], []])
    assert list(second) == list(_tables()["public_order_offences"]["columns_hint"])


def test_ppa_ee_tables_have_matching_validation_pairs() -> None:
    for table_id, table in _tables().items():
        ref = f"{NAMESPACE}.{table_id}"
        assert table["ref"] == ref
        assert table["rows_estimate"] > 0

        (validation,) = table["validations"]
        assert validation["id"] == ref
        assert validation["compare"] == "exact"
        assert f"FROM {ref}\n" in validation["odd_sql"]
        # The five-year file alone holds the whole month.
        assert f"{BASE_URL}{PREFIXES[table_id]}_2.csv" in validation["direct_sql"]
