from __future__ import annotations

import datetime
import json
import re
from pathlib import Path

import duckdb
import pytest

from odd.registry import load_registry

SOURCE_ID = "insecurity_insight.incidents"
NAMESPACE = "odd.insecurity_insight.latest"
API_URL = "https://data.humdata.org/api/3/action/package_show?id="
DATASETS = {
    "food_systems": "conflict-hunger-and-aid-security",
    "water_systems": "conflict-related-incidents-affecting-water-systems",
    "conflict_sexual_violence": "conflict-related-sexual-violence",
}
# (file name, last_modified) as listed on HDX. The first file of each dataset is the one to read.
FILES = {
    "food_systems": [
        ("2024-2026-conflict-related-incidents-affecting-food-systems-incident-data.xlsx", "2026-12-28T08:04:26"),
        ("2026-conflict-related-incidents-affecting-food-systems-incident-data.xlsx", "2026-12-29T00:00:00"),
        ("2024-2026-conflict-related-incidents-affecting-food-systems-overview-data.xlsx", "2026-12-29T00:00:00"),
        ("fivc-mali-2024.xlsx", "2026-12-29T00:00:00"),
    ],
    "water_systems": [
        ("2025-2026-conflict-related-incidents-affecting-water-systems-incident-data.xlsx", "2026-12-21T08:05:44"),
        ("2026-conflict-related-incidents-affecting-water-systems-incident-data.xlsx", "2026-12-29T00:00:00"),
    ],
    "conflict_sexual_violence": [
        ("2020-2026-conflict-related-sexual-violence-crsv-incident-data.xlsx", "2026-12-21T08:05:10"),
        ("2020-2025-conflict-related-sexual-violence-incident-data.xlsx", "2025-07-21T07:20:09"),
        ("2020-2026-political-related-sexual-violence-incident-data.xlsx", "2026-12-29T00:00:00"),
    ],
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


def _with_fixtures(sql: str, tmp_path: Path) -> str:
    """Point the three HDX API calls at local copies of the answers."""
    for table, dataset in DATASETS.items():
        resources = [{"url": f"https://data.humdata.org/x/{name}", "last_modified": modified} for name, modified in FILES[table]]
        result = {"metadata_modified": FILES[table][0][1], "resources": resources}
        fixture = tmp_path / f"{table}.json"
        fixture.write_text(json.dumps({"success": True, "result": result}), encoding="utf-8")
        assert sql.count(f"'{API_URL}{dataset}'") == 1
        sql = sql.replace(f"{API_URL}{dataset}", str(fixture))
    return sql


def _paths(tmp_path: Path) -> dict[str, str]:
    rows = duckdb.connect().execute(_with_fixtures(_source()["discovery"]["discover_sql"], tmp_path)).fetchall()
    assert {reader for _, reader, _ in rows} == {"sql"}
    assert len(rows) == len(DATASETS)
    return {name: path for name, _, path in rows}


def _read(tmp_path: Path, table: str, **values: str) -> dict:
    """Run the facade SQL on one upstream row, as text like read_xlsx returns it. Other columns are NULL."""
    sql, count = re.subn(r"read_xlsx\([^)]*\)", "sheet", _paths(tmp_path)[table])
    assert count == 1
    names = dict.fromkeys(re.findall(r'"([^"]+)"', sql))
    assert set(values) <= set(names)
    connection = duckdb.connect()
    connection.execute("CREATE TABLE sheet ({})".format(", ".join(f'"{name}" VARCHAR' for name in names)))
    connection.execute("INSERT INTO sheet VALUES ({})".format(", ".join("?" * len(names))), [values.get(name) for name in names])
    result = connection.execute(sql)
    columns = [column[0] for column in result.description]
    assert columns == list(_tables()[table]["columns_hint"])
    [row] = result.fetchall()
    return dict(zip(columns, row))


def test_source_metadata() -> None:
    source = _source()
    assert source["status"] == "candidate"
    assert source["categories"] == ["conflict-humanitarian"]
    assert "/by/3.0/igo/" in source["license_url"]
    # The three datasets do not share one licence, so the attribution names each of them.
    for part in ("Insecurity Insight", "CC BY 3.0 IGO", "sexual-violence): CC BY.", "Changes:", *DATASETS.values()):
        assert part in source["attribution"]
    assert source["requirements"]["duckdb_extensions"] == ["httpfs", "excel"]
    assert source["discovery"]["force_download"] is True
    assert list(_tables()) == list(DATASETS)


@pytest.mark.parametrize("table", DATASETS)
def test_validation_pair_uses_the_facade(table: str) -> None:
    entry = _tables()[table]
    [validation] = entry["validations"]
    assert entry["ref"] == validation["id"] == f"{NAMESPACE}.{table}"
    assert validation["compare"] == "exact"
    # File names change, so the control looks the file up too.
    assert f"{API_URL}{DATASETS[table]}'" in validation["direct_sql"]
    assert f"FROM {NAMESPACE}.{table}\n" in validation["odd_sql"]


def test_discovery_reads_the_current_multi_year_incident_files(tmp_path: Path) -> None:
    for table, path in _paths(tmp_path).items():
        url = f"https://data.humdata.org/x/{FILES[table][0][0]}"
        assert path.endswith(f"FROM read_xlsx('{url}', header = true, all_varchar = true)")


def test_release_is_the_newest_dataset_change(tmp_path: Path) -> None:
    sql = _with_fixtures(_source()["release"]["latest"]["resolve_sql"], tmp_path)
    assert duckdb.connect().execute(sql).fetchall() == [("2026-12-28",)]


def test_source_sql_has_no_blocked_words(tmp_path: Path) -> None:
    source = _source()
    for sql in (source["discovery"]["discover_sql"], source["release"]["latest"]["resolve_sql"], *_paths(tmp_path).values()):
        assert not set(re.findall(r"[a-z0-9_]+", sql.lower())) & BLOCKED_TOKENS


def test_shared_columns_are_typed_and_trimmed(tmp_path: Path) -> None:
    for table in DATASETS:
        event_id = "SIND Event ID" if table == "conflict_sexual_violence" else "Sind Event ID"
        values = {
            "Date": "46347",
            "Country ISO": "LBN",
            "Admin 1": " Southern Lebanon",
            "Reported Perpetrator Name": "Transitional Federal Government Forces ",
            event_id: "144142",
            "Date Event Entered": "46361",
            "Date Event Modified": "46367",
        }
        row = _read(tmp_path, table, **values)
        assert row["incident_date"] == datetime.date(2026, 11, 21)
        assert (row["date_entered"], row["date_modified"]) == (datetime.date(2026, 12, 5), datetime.date(2026, 12, 11))
        assert (row["country_iso3"], row["admin1"]) == ("LBN", "Southern Lebanon")
        assert row["perpetrator_name"] == "Transitional Federal Government Forces"
        assert row["event_id"] == 144142


def test_water_counts_and_yes_marks(tmp_path: Path) -> None:
    counts = {
        "Number Of Attacks Damaging/Destroying Water Infrastructure": "attacks_damaging_infrastructure",
        "Number Of Attacks Where Water Infrastructure Was Contaminated": "attacks_contaminating_infrastructure",
        "Number Of Attacks Where Water Infrastructure Was Looted": "attacks_looting_infrastructure",
        "Number Of Attacks Where Water Infrastructure Was Obstructed": "attacks_obstructing_infrastructure",
        "Number Of Attacks Where Water Infrastructure Was Disrupted": "attacks_disrupting_infrastructure",
        "Forceful Entry Into Water Infrastructure": "forceful_entries",
        "Take-Over Of Water Infrastructure": "takeovers",
    }
    values = {name: str(number) for number, name in enumerate(counts, start=1)}
    row = _read(tmp_path, "water_systems", **values, **{"Attacks on WASH Personnel": "Yes"})
    assert [row[column] for column in counts.values()] == list(range(1, len(counts) + 1))
    assert row["attacked_wash_personnel"] is True
    assert row["attacked_water_utility_workers"] is None


def test_sexual_violence_counts(tmp_path: Path) -> None:
    row = _read(tmp_path, "conflict_sexual_violence", **{"Number of Reported Victims": "12"})
    assert row["reported_victims"] == 12
    assert row["reported_deaths"] is None


def test_warnings_cover_pitfalls() -> None:
    warnings = {table: " ".join(entry["warnings"]) for table, entry in _tables().items()}
    for text in warnings.values():
        for part in ("do not rank countries", "Do not add the tables together", "admin1 is the finest place"):
            assert part in text
    assert "not a trend" in warnings["food_systems"]
    assert "not been independently verified" in warnings["conflict_sexual_violence"]
