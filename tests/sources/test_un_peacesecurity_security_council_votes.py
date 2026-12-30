from __future__ import annotations

from pathlib import Path

import duckdb

from odd.registry import load_registry


HDX = "https://data.humdata.org/dataset/"
URLS = {
    "votes": HDX + "247debe6-dba4-49ea-bb42-85f9a84ea5c7/resource/1ee0af24-709d-45ce-b638-444ba902c36e/download/dppa-scvotes.csv",
    "vetoes": HDX + "f67cf146-1cda-44e3-b468-2b086d85cb5a/resource/12377ab6-e4de-46cb-98b5-7c89ba18115b/download/dppa-scvetoes.csv",
}


def _source() -> dict:
    registry = load_registry(Path("registry/sources.yml"))
    return next(source for source in registry["sources"] if source["id"] == "un_peacesecurity.security-council.votes")


def _read(table_id: str, csv: str, tmp_path: Path) -> list[dict]:
    """Run the facade SQL on a local CSV and check its columns against the hints."""
    source = _source()
    con = duckdb.connect()
    paths = {name: path for name, _reader, path in con.execute(source["discovery"]["discover_sql"]).fetchall()}
    assert set(paths) == set(URLS)
    assert URLS[table_id] in paths[table_id]
    sample = tmp_path / f"{table_id}.csv"
    sample.write_bytes(csv.encode())
    result = con.execute(f"SELECT * FROM ({paths[table_id].replace(URLS[table_id], str(sample))}) ORDER BY id")
    columns = [column[0] for column in result.description]
    table = next(table for table in source["tables"] if table["id"] == table_id)
    assert columns == list(table["columns_hint"])
    return [dict(zip(columns, row)) for row in result.fetchall()]


def test_source_is_cc_by_igo_from_the_un_data_hub() -> None:
    source = _source()
    assert source["license_url"] == "https://creativecommons.org/licenses/by/3.0/igo/legalcode"
    assert "CC BY-IGO 3.0" in source["attribution"]
    assert [table["ref"] for table in source["tables"]] == [f"odd.un_peacesecurity.latest.{name}" for name in URLS]


def test_votes_split_members_and_clean_whitespace(tmp_path: Path) -> None:
    header = "id,year,date,resolution,meeting_record,draft,agenda_item,topic,category,region,outcome,yes,no,abstain,last_update\r\n"
    rows = _read(
        "votes",
        header
        + '1,2019,2019-02-27,2457\u00a0(2019),S/PV.8472,S/2019/179 ,Peace  in Africa,Africa,Thematic,,Adopted unanimously,"China,France",,,2026-12-29\r\n'
        + '2,2022,2022-09-30,,S/PV.9143,S/2022/720,Item,Topic,Thematic,,Not adopted - veto,"Latvia, United States",Russian Federation,"Brazil,India\r",2026-12-29\r\n',
        tmp_path,
    )
    assert (rows[0]["resolution"], rows[0]["draft"], rows[0]["agenda_item"]) == ("2457 (2019)", "S/2019/179", "Peace in Africa")
    assert (rows[0]["yes"], rows[0]["no"], rows[0]["abstain"]) == (["China", "France"], [], [])
    assert rows[1]["resolution"] is None
    assert (rows[1]["yes"], rows[1]["no"], rows[1]["abstain"]) == (
        ["Latvia", "United States"],
        ["Russian Federation"],
        ["Brazil", "India"],
    )


def test_vetoes_rename_hash_columns_and_clean_drafts(tmp_path: Path) -> None:
    header = (
        "id,year,date,draft_res#,record,url_for_res#,url_for_record,#_of_pms,agenda,short_agenda,"
        "china,russian_federation_ussr,france,united_states,united_kingdom,last_update\r\n"
    )
    (row,) = _read(
        "vetoes",
        header + '240,2017,2017-12-18,S/2017/1060\u00a0,8139,https://a.example,https://b.example,1,"The\nsituation",Topic,0,0,0,1,0,2026-12-28\r\n',
        tmp_path,
    )
    assert (row["draft"], row["agenda"]) == ("S/2017/1060", "The situation")
    assert (row["n_vetoing_members"], row["china"], row["united_states"]) == (1, 0, 1)
