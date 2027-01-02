from __future__ import annotations

import re
from datetime import date
from pathlib import Path

import duckdb

from odd.registry import load_registry
from odd.source_sql_policy import check_source_sql


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "kbw.voter-register"
NAMESPACE = "odd.kbw_voter_register.latest"
TABLE_ID = "municipality_quarter"
MAIN_PAGE = "https://danewyborcze.kbw.gov.pl/indexc4fa.html?title=Strona_g%C5%82%C3%B3wna"
YEAR_PAGE = "https://danewyborcze.kbw.gov.pl/index' || left(md5('title=Rejestr_wyborc%C3%B3w_{release}'), 4) || '.html?title=Rejestr_wyborc%C3%B3w_{release}"
FILE_2015 = "https://danewyborcze.kbw.gov.pl/dane/RW/2005-2015/rejestr_wyborcow_2015_kw_4.csv"
# Words the native source SQL policy rejects, also inside string literals.
BLOCKED_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
    "getvariable", "current_setting", "duckdb_settings", "duckdb_secrets",
}  # fmt: skip

# Headers of the three layouts (2015 Q4-2022 Q3: 19 columns; 2022 Q4-2023 Q2: 21; 2023 Q3 on: 13).
OLD_HEADER = [
    "Kod TERYT", "Gmina", "Powiat", "Delegatura", "Liczba mieszkańców", "Liczba wyborców ogółem",
    "Liczba wyborców wpisanych z urzędu", "Liczba wyborców wpisanych na wniosek",
    "Informacja o liczbie wyborców wpisanych ogółem (art. 19) w części A",
    "Informacja o liczbie wyborców wpisanych § 1 (Z2A)", "Informacja o liczbie wyborców wpisanych § 2 (Z2B)",
    "Informacja o liczbie wyborców wpisanych § 3 (Z2C)", "Informacja o liczbie wyborców wpisanych w części B (ZUE)",
    "Informacja o liczbie wyborców skreślonych (§ 6 ust. 1) w części A ogółem",
    "Informacja o liczbie wyborców skreślonych w części A pkt 1 (R41)",
    "Informacja o liczbie wyborców skreślonych w części A pkt 2 (R42)",
    "Informacja o liczbie wyborców skreślonych w części A pkt 3 (R43)",
    "Informacja o liczbie wyborców skreślonych (§ 6 ust. 2) w części A (R41b)",
    "Informacja o liczbie wyborców skreślonych w części B ogółem (RUE)",
]  # fmt: skip
UK_HEADER = OLD_HEADER[:13] + ["Informacja o liczbie wyborców wpisanych w części B (ZUK)"] + OLD_HEADER[13:] + [
    "Informacja o liczbie wyborców skreślonych w części B ogółem (RUK)"
]
CRW_HEADER = OLD_HEADER[:6] + [
    "Liczba wyborców ujętych w stałym obwodzie w CRW z urzędu na podstawie adresu stałego zameldowania",
    "Liczba wyborców ujętych w stałym obwodzie w CRW na wniosek",
    "w tym liczba wyborców posiadających obywatelstwo krajów UE",
    "w tym liczba wyborców posiadających obywatelstwo UK",
    "Liczba osób pozbawionych prawa wybierania ogółem",
    "w tym liczba osób pozbawionych prawa wybierania posiadających obywatelstwo krajów UE",
    "w tym liczba osób pozbawionych prawa wybierania posiadających obywatelstwo UK",
]


def _csv(header: list[str], rows: list[list[object]]) -> str:
    """A KBW file: BOM, quoted header, powiat subtotal, section row with 4 fields, gminas, Suma."""
    lines = ["\ufeff" + ";".join(f'"{name}"' for name in header)]
    for row in rows:
        cells = []
        for value in row:
            # Text cells are quoted with inner quotes doubled, so the code cell becomes "=""020101""".
            cells.append(str(value) if isinstance(value, int) else '"' + str(value).replace('"', '""') + '"')
        lines.append(";".join(cells))
    return "\r\n".join(lines) + "\r\n"


def _numbers(count: int, start: int) -> list[int]:
    return list(range(start, start + count))


OLD_FILE = _csv(
    OLD_HEADER,
    [
        ["Powiat bolesławiecki", "", "", "", *_numbers(15, 1000)],
        ['="020101"', "m. Bolesławiec", "bolesławiecki", "Jelenia Góra", 37355, 31374, 31297, 77, 77, 61, 6, 10, 0, 255, 65, 180, 10, 0, 0],
        ["Miasto na prawach powiatu", "", "", ""],
        ['="126101"', "m. Kraków", "Kraków", "Kraków", 703698, 579420, 572538, 6882, 6832, 5762, 1, 1069, 50, 9733, 1784, 6880, 1069, 0, 0],
        ["Suma", "", "", "", *_numbers(15, 5000)],
    ],
)
UK_FILE = _csv(
    UK_HEADER,
    [
        ['="020101"', "m. Bolesławiec", "bolesławiecki", "Jelenia Góra", 34705, 28969, 28898, 71, 71, 57, 2, 12, 0, 0, 348, 98, 238, 12, 0, 0, 0],
        ["Suma", "", "", "", *_numbers(17, 5000)],
    ],
)
CRW_FILE = _csv(
    CRW_HEADER,
    [
        ["Powiat bolesławiecki", "", "", "", *_numbers(9, 1000)],
        ['="020101"', "m. Bolesławiec", "bolesławiecki", "Jelenia Góra", 33316, 28232, 28106, 126, 0, 0, 98, 0, 0],
        ["Miasto na prawach powiatu", "", "", ""],
        ['="146502"', "Bemowo", "Warszawa", "Warszawa", 114668, 90000, 88000, 2000, 300, 12, 250, 0, 0],
        ["Suma", "", "", "", *_numbers(9, 5000)],
    ],
)
YEAR_PAGE_HTML = (
    '<a class="external text" href="dane/RW/2026/rejestr_wyborcow_2026_kw_1.csv">Rejestr wyborców według gmin - 1 kwartał 2026</a>'
    '<a class="external text" href="dane/RW/2026/rejestr_wyborcow_woj_2026_kw_1.csv">według województw</a>'
    '<a class="external text" href="dane/RW/2026/rejestr_wyborcow_del_2026_kw_1.csv">według Delegatur</a>'
    '<a class="external text" href="dane/RW/2026/rejestr_wyborcow_2026_kw_2.csv">Rejestr wyborców według gmin - 2 kwartał 2026</a>'
    '<a class="external text" href="dane/RW/2026/rejestr_wyborcow_2026_kw_3.csv">Rejestr wyborców według gmin - 3 kwartał 2026</a>'
)
MAIN_PAGE_HTML = "".join(
    f'<li><a href="index{code}.html?title=Rejestr_wyborc%C3%B3w_{year}" title="Rejestr wyborców {year}">{year} r.</a></li>'
    for code, year in (("c17a", "2005-2015"), ("f274", "2016"), ("a327", "2025"), ("9ea4", "2026"), ("2d70", "2020"))
)


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _table() -> dict:
    [table] = _source()["tables"]
    return table


def _discover(tmp_path: Path, release: str = "2026") -> str:
    """Run discover_sql against a local copy of the release year's page; return the table SQL."""
    page = tmp_path / "year.html"
    page.write_text(YEAR_PAGE_HTML, encoding="utf-8")
    sql = _source()["discovery"]["discover_sql"]
    assert sql.count(f"read_text('{YEAR_PAGE}')") == 1
    sql = sql.replace(f"read_text('{YEAR_PAGE}')", f"read_text('{page}')").replace("{release}", release)
    rows = duckdb.connect().execute(sql).fetchall()
    assert [row[:2] for row in rows] == [(TABLE_ID, "sql")]
    return rows[0][2]


def test_voter_register_is_a_cc0_httpfs_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["categories"] == ["elections"]
    assert source["geography"] == [{"level": "country", "code": "PL"}]
    assert source["license_url"] == "https://dane.gov.pl/pl/dataset/4582"
    for part in ("CC0 1.0", "Krajowe Biuro Wyborcze", "Rejestr wyborców", "Changes:"):
        assert part in source["attribution"]
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["discovery"]["namespace"] == NAMESPACE

    table = _table()
    assert table["id"] == TABLE_ID
    assert table["ref"] == f"{NAMESPACE}.{TABLE_ID}"
    assert table["rows_basis"] == "full"
    assert table["rows_estimate"] == 44 * 2494 + 8 * 2

    release = source["release"]
    assert release["latest"]["method"] == "html-listing"
    assert release["latest"]["url"] == MAIN_PAGE
    assert release["pinned"] == {"duckdb_setting": "kbw_voter_register_release", "example": "2026"}


def test_latest_release_is_the_newest_year_page(tmp_path: Path) -> None:
    page = tmp_path / "main.html"
    page.write_text(MAIN_PAGE_HTML, encoding="utf-8")
    sql = _source()["release"]["latest"]["resolve_sql"]
    assert sql.count(MAIN_PAGE) == 1
    # '2005-2015' must not win, and the result is the plain year used in {release}.
    assert duckdb.connect().execute(sql.replace(MAIN_PAGE, str(page))).fetchall() == [("2026",)]


def test_source_sql_is_single_statement_and_allowed(tmp_path: Path) -> None:
    source = _source()
    resolve_sql = source["release"]["latest"]["resolve_sql"]
    discover_sql = source["discovery"]["discover_sql"]
    path = _discover(tmp_path)
    for sql in (resolve_sql, discover_sql):
        assert sql.count(";") == 1
        assert not set(re.findall(r"[A-Za-z0-9_]+", sql.lower())) & BLOCKED_TOKENS
    assert ";" not in path
    assert "delim = chr(59)" in path
    assert not set(re.findall(r"[A-Za-z0-9_]+", path.lower())) & BLOCKED_TOKENS
    assert len(duckdb.extract_statements(path)) == 1
    assert check_source_sql(SOURCE_ID, resolve_sql) is True
    assert check_source_sql(SOURCE_ID, discover_sql.replace("{release}", "2026")) is True
    assert check_source_sql(SOURCE_ID, path) is True


def test_discovery_lists_every_quarterly_file_in_order(tmp_path: Path) -> None:
    path = _discover(tmp_path)
    urls = re.findall(r"'(https://danewyborcze\.kbw\.gov\.pl/dane/RW/[^']+\.csv)'", path)
    # 2015 Q4 from the archive folder, four files per complete year, then the quarters linked on the 2026 page.
    assert urls[0] == FILE_2015
    assert urls[1:5] == [f"https://danewyborcze.kbw.gov.pl/dane/RW/2016/rejestr_wyborcow_2016_kw_{q}.csv" for q in (1, 2, 3, 4)]
    assert urls[-3:] == [f"https://danewyborcze.kbw.gov.pl/dane/RW/2026/rejestr_wyborcow_2026_kw_{q}.csv" for q in (1, 2, 3)]
    assert len(urls) == 1 + 10 * 4 + 3
    assert len(set(urls)) == len(urls)
    assert not [url for url in urls if "_woj_" in url or "_del_" in url]


def test_facade_keeps_gminas_and_aligns_the_three_layouts(tmp_path: Path) -> None:
    folder = tmp_path / "RW"
    for name, text in (
        ("2005-2015/rejestr_wyborcow_2015_kw_4.csv", OLD_FILE),
        ("2022/rejestr_wyborcow_2022_kw_4.csv", UK_FILE),
        ("2026/rejestr_wyborcow_2026_kw_3.csv", CRW_FILE),
    ):
        (folder / name).parent.mkdir(parents=True, exist_ok=True)
        (folder / name).write_text(text, encoding="utf-8", newline="")
    path = _discover(tmp_path)
    urls = re.findall(r"'(https://danewyborcze\.kbw\.gov\.pl/dane/RW/[^']+\.csv)'", path)
    keep = {FILE_2015, urls[-3:][-1], "https://danewyborcze.kbw.gov.pl/dane/RW/2022/rejestr_wyborcow_2022_kw_4.csv"}
    local = path
    for url in urls:
        if url in keep:
            local = local.replace(f"'{url}'", f"'{url.replace('https://danewyborcze.kbw.gov.pl/dane/RW', str(folder))}'")
        else:
            local = local.replace(f"'{url}', ", "").replace(f", '{url}'", "")
    result = duckdb.connect().execute(local)
    assert [column[0] for column in result.description] == list(_table()["columns_hint"])
    rows = {(row[0], row[1], row[3]): row for row in result.fetchall()}

    # Subtotal, section and Suma rows are gone; every gmina row of every layout is kept.
    assert sorted(rows) == [(2015, 4, "020101"), (2015, 4, "126101"), (2022, 4, "020101"), (2026, 3, "020101"), (2026, 3, "146502")]

    old = rows[(2015, 4, "126101")]
    assert old[2:8] == (date(2015, 12, 31), "126101", "małopolskie", "Kraków", "m. Kraków", "Kraków")
    assert old[8:14] == (703698, 579420, 572538, 6882, 50, None)  # voters_uk_citizens not yet published
    assert old[14:17] == (None, None, None)  # disenfranchised* only from 2023 Q3
    assert old[17:21] == (6832, 5762, 1, 1069)
    assert old[21:28] == (9733, 1784, 6880, 1069, 0, 0, None)

    uk = rows[(2022, 4, "020101")]
    assert uk[13] == 0 and uk[27] == 0  # ZUK / RUK columns exist from 2022 Q4

    crw = rows[(2026, 3, "146502")]
    assert crw[2:8] == (date(2026, 9, 30), "146502", "mazowieckie", "Warszawa", "Bemowo", "Warszawa")
    assert crw[8:17] == (114668, 90000, 88000, 2000, 300, 12, 250, 0, 0)
    assert crw[17:28] == (None,) * 11


def test_validation_pair_uses_the_facade() -> None:
    [validation] = _table()["validations"]
    assert validation["id"] == f"{NAMESPACE}.{TABLE_ID}"
    assert validation["release"] == "latest"
    assert validation["source_release_floats"] is True
    assert validation["compare"] == "exact"
    assert validation["limit"] == 3
    assert f"FROM {NAMESPACE}.{TABLE_ID}" in validation["odd_sql"]
    assert "read_csv" not in validation["odd_sql"]
    assert "WHERE quarter = 3 AND year IN (2016, 2021, 2026)" in validation["odd_sql"]
    for year in (2016, 2021, 2026):
        assert f"/RW/{year}/rejestr_wyborcow_{year}_kw_3.csv" in validation["direct_sql"]
    assert "null_padding = true" in validation["direct_sql"]
    assert "union_by_name = true" in validation["direct_sql"]


def test_warnings_cover_pitfalls() -> None:
    table = _table()
    warnings = " ".join(table["warnings"])
    for part in (
        "always filter or group by year and quarter",
        "fourth quarter of 2022",
        "third quarter of 2023",
        "A NULL means the file has no such column, not zero",
        "Warsaw is its 18 city districts",
        "key on teryt",
        "SET VARIABLE kbw_voter_register_release = '2026'",
        "not wired",
        "Smoke sample (2027-01-02)",
    ):
        assert part in warnings
    hints = table["columns_hint"]
    assert "leading zero" in hints["teryt"]
    assert "NULL before the third quarter of 2023" in hints["disenfranchised"]
    assert "NULL from the third quarter of 2023" in hints["on_request_polish_citizens"]
