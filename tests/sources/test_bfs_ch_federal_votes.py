from __future__ import annotations

import json
import re
from pathlib import Path

import duckdb

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "bfs_ch.federal-votes"
NAMESPACE = "odd.bfs_ch_federal_votes.latest"
CKAN_API = (
    "https://ckan.opendata.swiss/api/3/action/package_show?"
    "id=echtzeitdaten-zu-den-eidgenossischen-abstimmungen-gemeindestand-am-datum-der-abstimmung"
)
TABLES = ["proposals", "canton_results", "municipality_results"]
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


def _tokens(sql: str) -> set[str]:
    return set(re.findall(r"[A-Za-z0-9_]+", sql.lower()))


def _result(abstimmtag: str, ja: int, nein: int, eligible: int, *, beendet: bool | None = None) -> dict:
    result = {
        "gebietAusgezaehlt": True,
        "jaStimmenInProzent": 100 * ja / (ja + nein),
        "jaStimmenAbsolut": ja,
        "neinStimmenAbsolut": nein,
        "stimmbeteiligungInProzent": 100 * (ja + nein) / eligible,
        "eingelegteStimmzettel": ja + nein,
        "anzahlStimmberechtigte": eligible,
        "gueltigeStimmen": ja + nein,
    }
    if beendet is not None:
        result["vorlageBeendet"] = beendet
    return result


def _vote_file(path: Path) -> None:
    """A miniature BFS result file with the real nesting and two proposals."""
    def gemeinde(nr: str, name: str, ja: int, nein: int, eligible: int) -> dict:
        return {"geoLevelnummer": nr, "geoLevelname": name, "geoLevelParentnummer": "112",
                "resultat": _result("20240609", ja, nein, eligible)}

    def vorlage(vid: int, art: int, haupt, accepted: bool, rows: list[tuple]) -> dict:
        ja = sum(r[2] for r in rows)
        nein = sum(r[3] for r in rows)
        eligible = sum(r[4] for r in rows)
        return {
            "vorlagenId": vid, "reihenfolgeAnzeige": vid,
            "vorlagenTitel": [{"langKey": k, "text": f"{k} title {vid}"} for k in ("de", "fr", "it", "rm", "en")],
            "vorlageBeendet": True, "provisorisch": False, "vorlageAngenommen": accepted,
            "vorlagenArtId": art, "hauptvorlagenId": haupt, "reserveInfoText": None, "doppeltesMehr": True,
            "staende": {"jaStaendeGanz": 1, "neinStaendeGanz": 0, "anzahlStaendeGanz": 20,
                        "jaStaendeHalb": 0, "neinStaendeHalb": 0, "anzahlStaendeHalb": 6},
            "resultat": _result("20240609", ja, nein, eligible),
            "kantone": [{
                "geoLevelnummer": "1", "geoLevelname": "Zürich",
                "resultat": _result("20240609", ja, nein, eligible, beendet=True),
                "bezirke": [{"geoLevelnummer": "112", "geoLevelname": "Bezirk Zürich",
                             "resultat": _result("20240609", ja, nein, eligible)}],
                "gemeinden": [gemeinde(*r) for r in rows],
                "zaehlkreise": [{"geoLevelnummer": "10261", "geoLevelname": "Kreis 1", "geoLevelParentnummer": "261",
                                 "resultat": _result("20240609", 1, 1, 4)}],
            }],
            "raumgliederungen": [],
        }

    rows = [("261", "Zürich", 56680, 56178, 235069), ("9010", "ZH-Ausland-CH", 100, 50, 300)]
    path.write_text(json.dumps({
        "abstimmtag": "20240609",
        "timestamp": "2024-09-02T11:26:25",
        "spatial_reference": [{"spatial_unit": "voge", "spatial_date": "2024-03-01"}],
        "schweiz": {"geoLevelnummer": 0, "geoLevelname": "Schweiz", "nochKeineInformation": False,
                    "vorlagen": [vorlage(6670, 3, 0, False, rows), vorlage(6822, 5, 6821, True, rows)]},
    }))


def _ckan_file(path: Path, vote_file: Path) -> None:
    path.write_text(json.dumps({"success": True, "result": {"resources": [
        {"coverage": "2024-06-09", "download_url": str(vote_file)},
        {"coverage": "1981-06-14", "download_url": "https://dam-api.bfs.admin.ch/hub/api/dam/assets/11708452/master"},
        {"coverage": "2999-01-01", "download_url": "https://ogd-static.voteinfo-app.ch/v1/ogd/future.json"},
    ]}}))


def _offline(sql: str, ckan_file: Path) -> str:
    assert sql.count(CKAN_API) == 1
    return sql.replace(CKAN_API, str(ckan_file)).strip().rstrip(";")


def test_bfs_ch_federal_votes_is_an_attributed_ckan_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "ckan"
    assert source["categories"] == ["elections"]
    assert source["license_url"] == "https://opendata.swiss/en/terms-of-use"
    # Attribution approved by BFS/FSO on 2026-12-24 (issue #1162).
    assert source["attribution"] == (
        "Source: Swiss Federal Statistical Office (FSO), Real-time data on federal popular votes, opendata.swiss"
    )
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["discovery"]["namespace"] == NAMESPACE
    assert list(_tables()) == TABLES
    assert source["release"]["pinned"] == {"duckdb_setting": "bfs_ch_federal_votes_date", "example": "20240609"}


def test_bfs_ch_federal_votes_resolves_urls_from_the_voting_day_dataset() -> None:
    source = _source()
    resolve_sql = source["release"]["latest"]["resolve_sql"]
    discover_sql = source["discovery"]["discover_sql"]

    # BFS recommends the voting-day municipal-boundaries dataset and resolving resource
    # URLs through the CKAN API instead of hard-coding them.
    for sql in (resolve_sql, discover_sql):
        assert f"read_json('{CKAN_API}')" in sql
        assert "echtzeitdaten-am-abstimmungstag" not in sql
        assert "voteinfo-app.ch" not in sql and "dam-api" not in sql
        body = sql.strip().rstrip(";")
        assert ";" not in body
        assert not _tokens(body) & BLOCKED_TOKENS
    assert "<= current_date" in resolve_sql


def test_bfs_ch_federal_votes_latest_skips_announced_future_votes(tmp_path: Path) -> None:
    vote = tmp_path / "vote.json"
    ckan = tmp_path / "ckan.json"
    _vote_file(vote)
    _ckan_file(ckan, vote)
    resolve_sql = _offline(_source()["release"]["latest"]["resolve_sql"], ckan)

    assert duckdb.connect().execute(resolve_sql).fetchone() == ("20240609",)


def test_bfs_ch_federal_votes_discovery_builds_three_safe_sql_tables(tmp_path: Path) -> None:
    vote = tmp_path / "vote.json"
    ckan = tmp_path / "ckan.json"
    _vote_file(vote)
    _ckan_file(ckan, vote)
    discover_sql = _offline(_source()["discovery"]["discover_sql"], ckan)
    con = duckdb.connect()

    rows = {row[0]: row for row in con.execute(discover_sql.replace("{release}", "20240609")).fetchall()}
    assert list(rows) == TABLES
    for name, reader, path, layer, options in rows.values():
        assert reader == "sql" and layer is None and options is None
        assert ";" not in path
        assert not _tokens(path) & BLOCKED_TOKENS
        assert re.findall(r"read_json\('([^']+)'", path) == [str(vote)]

    # An unknown vote date yields no tables instead of a broken URL.
    assert con.execute(discover_sql.replace("{release}", "19990101")).fetchall() == []

    tables = _tables()
    for name, (_, _, path, _, _) in rows.items():
        con.execute(f"CREATE OR REPLACE TEMP VIEW t AS {path}")
        columns = [row[0] for row in con.execute("DESCRIBE t").fetchall()]
        assert columns == list(tables[name]["columns_hint"]), name

    proposals = con.execute(
        f"SELECT vorlagen_id, vorlagen_art_id, hauptvorlagen_id, titel_en, vorlage_angenommen, ja_stimmen, "
        f"abstimmtag FROM ({rows['proposals'][2]}) ORDER BY vorlagen_id"
    ).fetchall()
    # hauptvorlagenId 0 (newer files) is normalised to NULL like old files.
    assert [p[:5] for p in proposals] == [
        (6670, 3, None, "en title 6670", False),
        (6822, 5, 6821, "en title 6822", True),
    ]
    assert str(proposals[0][6]) == "2024-06-09"

    municipalities = con.execute(
        f"SELECT gemeinde_nr, gemeinde, kanton_nr, bezirk_nr, ja_stimmen, nein_stimmen, stimmberechtigte "
        f"FROM ({rows['municipality_results'][2]}) WHERE vorlagen_id = 6670 ORDER BY gemeinde_nr"
    ).fetchall()
    # Municipalities only - no districts or Zürich counting circles (10261).
    assert municipalities == [
        (261, "Zürich", 1, 112, 56680, 56178, 235069),
        (9010, "ZH-Ausland-CH", 1, 112, 100, 50, 300),
    ]
    canton_total = con.execute(
        f"SELECT ja_stimmen FROM ({rows['canton_results'][2]}) WHERE vorlagen_id = 6670"
    ).fetchone()
    assert canton_total == (56780,)


def test_bfs_ch_federal_votes_validations_pin_one_vote_and_match_direct_sql() -> None:
    for table_id, table in _tables().items():
        assert table["ref"] == f"{NAMESPACE}.{table_id}"
        assert table["rows_basis"] == "full"
        assert table["rows_estimate"] > 0
        assert re.fullmatch(r"\d{4}-\d{2}-\d{2}", table["rows_as_of"])
        (validation,) = table["validations"]
        assert validation["id"] == table["ref"]
        assert validation["source_release"] == "20240609"
        assert validation["compare"] == "exact"
        assert "SET VARIABLE bfs_ch_federal_votes_date = '20240609';" in validation["odd_sql"]
        assert f"FROM {table['ref']}" in validation["odd_sql"]
        assert CKAN_API in validation["direct_sql"]
        assert "CAST(r.coverage AS DATE) = DATE '2024-06-09'" in validation["direct_sql"]
        odd_select = validation["odd_sql"].split("\nSELECT ")[1].split("\nFROM")[0]
        aliases = [c.strip().split(" AS ")[-1] for c in re.split(r",\s*", odd_select.replace("\n", " "))]
        direct_select = validation["direct_sql"].split("\nSELECT ")[-1].split("\nFROM")[0]
        assert [c.strip().split(" AS ")[-1] for c in re.split(r",\s*(?![^()]*\))", direct_select.replace("\n", " "))] == aliases
        assert validation["direct_sql"].rstrip().endswith(f"LIMIT {validation['limit']};")
        assert validation["odd_sql"].rstrip().endswith(f"LIMIT {validation['limit']};")


def test_bfs_ch_federal_votes_warns_about_grain_abroad_units_and_provisional_results() -> None:
    tables = _tables()
    municipality_warnings = " ".join(tables["municipality_results"]["warnings"])
    assert "Always filter or group by vorlagen_id" in municipality_warnings
    assert "9000 and above" in municipality_warnings
    assert "zaehlkreise" in municipality_warnings
    proposal_warnings = " ".join(tables["proposals"]["warnings"])
    assert "provisorisch" in proposal_warnings
    assert "deciding question" in proposal_warnings
    assert "bfs_ch_federal_votes_date" in proposal_warnings
