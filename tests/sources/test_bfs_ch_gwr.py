from __future__ import annotations

import re
from pathlib import Path

import duckdb

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "bfs_ch.gwr"
NAMESPACE = "odd.bfs_ch.latest"
BASE_URL = "zip://https://public.madd.bfs.admin.ch/"
MEMBERS = {
    "buildings": "gebaeude_batiment_edificio.csv",
    "dwellings": "wohnung_logement_abitazione.csv",
    "gwr_codes": "kodes_codes_codici.csv",
}
CANTONS = {
    "ag", "ai", "ar", "be", "bl", "bs", "fr", "ge", "gl", "gr", "ju", "lu", "ne",
    "nw", "ow", "sg", "sh", "so", "sz", "tg", "ti", "ur", "vd", "vs", "zg", "zh",
}  # fmt: skip


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _tables() -> dict[str, dict]:
    return {table["id"]: table for table in _source()["tables"]}


def _paths() -> dict[str, str]:
    rows = duckdb.connect().execute(_source()["discovery"]["discover_sql"]).fetchall()
    assert {reader for _, reader, _ in rows} == {"sql"}
    return {name: path for name, _, path in rows}


def _files(path: str, member: str) -> list[str]:
    return re.findall(rf"'{re.escape(BASE_URL)}([a-z]{{2}})\.zip/{re.escape(member)}'", path)


def _local_facade(tmp_path: Path, table_id: str, rows: dict[str, dict[str, str]]) -> str:
    """Write one TSV per canton in ``rows`` and point the facade at those files only."""
    path = _paths()[table_id]
    member = MEMBERS[table_id]
    # Upstream dwellings have no canton column; ODD adds it.
    columns = [c for c in _tables()[table_id]["columns_hint"] if not (table_id == "dwellings" and c == "GDEKT")]
    files = []
    for canton, values in rows.items():
        folder = tmp_path / f"{canton}.zip"
        folder.mkdir()
        lines = ["\t".join(columns), "\t".join(values.get(column, "") for column in columns)]
        (folder / member).write_text("\r\n".join(lines) + "\r\n", encoding="utf-8", newline="")
        files.append(f"'{(folder / member).as_posix()}'")
    return re.sub(r"read_csv\(\[.*?\]", lambda _: f"read_csv([{', '.join(files)}]", path, count=1, flags=re.DOTALL)


def test_gwr_is_an_open_keyless_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["license_url"] == "https://data.geo.admin.ch/ch.bfs.gebaeude_wohnungs_register/license.txt"
    assert "Swiss Federal Statistical Office" in source["attribution"]
    assert "auth" not in source
    assert source["discovery"]["namespace"] == NAMESPACE
    assert {"name": "zipfs", "repository": "community"} in source["requirements"]["duckdb_extensions"]


def test_gwr_facades_read_every_canton_once_and_the_smallest_first() -> None:
    paths = _paths()

    assert list(paths) == list(MEMBERS)
    for table_id in ("buildings", "dwellings"):
        files = _files(paths[table_id], MEMBERS[table_id])
        assert len(files) == 26
        assert set(files) == CANTONS
        assert files[0] == "ai"
    assert _files(paths["gwr_codes"], MEMBERS["gwr_codes"]) == ["ai"]


def test_gwr_buildings_are_typed_and_keep_quotes_and_bad_values_apart(tmp_path: Path) -> None:
    sql = _local_facade(
        tmp_path,
        "buildings",
        {
            "ai": {"EGID": "1", "GDEKT": "AI", "GBEZ": 'Gasthaus "Rössli', "GKODE": "2676490.5", "GEXPDAT": "2026-12-26"},
            "zg": {"EGID": "2", "GDEKT": "ZG", "LPARZ": "0166", "GANZWHG": "n/a", "GWAERDATH1": "2001-02-30"},
        },
    )
    con = duckdb.connect()

    described = {row[0]: row[1] for row in con.execute(f"DESCRIBE {sql}").fetchall()}
    hints = _tables()["buildings"]["columns_hint"]
    assert described == {column: hint.split()[0] for column, hint in hints.items()}
    assert con.execute(
        f"SELECT EGID, GDEKT, GBEZ, GKODE, LPARZ, GANZWHG, GWAERDATH1, CAST(GEXPDAT AS VARCHAR) FROM ({sql}) ORDER BY EGID"
    ).fetchall() == [
        (1, "AI", 'Gasthaus "Rössli', 2676490.5, None, None, None, "2026-12-26"),
        (2, "ZG", None, None, "0166", None, None, None),
    ]


def test_gwr_dwellings_get_the_canton_from_the_file_name(tmp_path: Path) -> None:
    sql = _local_facade(
        tmp_path,
        "dwellings",
        {"ai": {"EGID": "1", "EWID": "1", "WAREA": "90"}, "zg": {"EGID": "2", "EWID": "3", "WAREA": "70"}},
    )
    con = duckdb.connect()

    described = {row[0]: row[1] for row in con.execute(f"DESCRIBE {sql}").fetchall()}
    hints = _tables()["dwellings"]["columns_hint"]
    assert described == {column: hint.split()[0] for column, hint in hints.items()}
    assert con.execute(f"SELECT GDEKT, EGID, EWID, WAREA FROM ({sql}) WHERE GDEKT = 'ZG'").fetchall() == [("ZG", 2, 3, 70)]


def test_gwr_validations_compare_one_canton() -> None:
    for table_id, table in _tables().items():
        (validation,) = table["validations"]
        assert table["ref"] == validation["id"] == f"{NAMESPACE}.{table_id}"
        assert validation["compare"] == "exact"
        assert f"FROM {table['ref']}\n" in validation["odd_sql"]
        assert len(re.findall(r"zip://", validation["direct_sql"])) == 1
        if table_id != "gwr_codes":
            assert f"{BASE_URL}zg.zip/{MEMBERS[table_id]}" in validation["direct_sql"]
            assert "GDEKT = 'ZG'" in validation["odd_sql"]
