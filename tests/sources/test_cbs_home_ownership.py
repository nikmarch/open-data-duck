from __future__ import annotations

import json
import re
from pathlib import Path
from urllib.parse import unquote

import duckdb

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "cbs.home-ownership"
NAMESPACE = "odd.cbs_home_ownership.latest"
BASE_URL = "https://opendata.cbs.nl/ODataApi/odata"
TABLES = ["homes_by_owner", "rental_homes_portfolio", "landlords", "rent_increase", "home_ownership_codes"]
OCCUPANCIES = ["T001742", "A059380", "A059382", "A059383"]
PORTFOLIO_CODES = ["T001757", *(f"A0697{n}" for n in range(11, 36))]
LANDLORD_CODES = ["T001756", *(f"A069{n}" for n in range(685, 710))]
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


def _discovery_paths() -> dict[str, str]:
    discover_sql = _source()["discovery"]["discover_sql"]
    rows = duckdb.connect().execute(discover_sql.rstrip().rstrip(";")).fetchall()
    assert all(reader == "sql" for _, reader, _ in rows)
    return {name: path for name, _, path in rows}


def _urls(sql: str) -> list[str]:
    return re.findall(r"'(https://[^']+)'", sql)


def _records(sql: str, tmp_path: Path, rows_by_url: dict[str, list[dict]]) -> list[dict]:
    for index, (url, rows) in enumerate(rows_by_url.items()):
        fixture = tmp_path / f"fixture_{index}.json"
        fixture.write_text(json.dumps({"odata.metadata": "x", "value": rows}), encoding="utf-8")
        assert f"'{url}'" in sql
        sql = sql.replace(f"'{url}'", f"'{fixture}'")
    relation = duckdb.connect().execute(sql)
    columns = [column[0] for column in relation.description]
    return [dict(zip(columns, row)) for row in relation.fetchall()]


def test_cbs_home_ownership_is_a_cc_by_get_only_odata_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["categories"] == ["property-housing"]
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert "CC BY 4.0" in source["attribution"]
    for dataset in ("86286NED", "86287NED", "86288NED", "83162NED"):
        assert dataset in source["attribution"]
    assert source["discovery"]["namespace"] == NAMESPACE
    assert source["discovery"]["force_download"] is True
    assert list(_tables()) == TABLES


def test_cbs_home_ownership_validation_pairs_use_facades() -> None:
    for table in _tables().values():
        [validation] = table["validations"]
        assert table["ref"] == f"{NAMESPACE}.{table['id']}"
        assert validation["id"] == table["ref"]
        assert validation["compare"] == "exact"
        assert f"read_json_auto('{BASE_URL}/" in validation["direct_sql"]
        assert "SET force_download = true;" in validation["direct_sql"]
        assert f"FROM {table['ref']}" in validation["odd_sql"]
        assert "read_json" not in validation["odd_sql"]
        assert "force_download" not in validation["odd_sql"]


def test_cbs_home_ownership_discovery_is_safe_and_covers_every_slice() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]
    assert not set(re.findall(r"[a-z0-9_]+", discover_sql.lower())) & BLOCKED_TOKENS
    assert discover_sql.count(";") == 1

    paths = _discovery_paths()
    assert list(paths) == TABLES
    # A missing slice would silently drop homes.
    homes = [unquote(url) for url in _urls(paths["homes_by_owner"])]
    assert [re.findall(r"eq '([^']+)'", url) for url in homes] == [[code] for code in OCCUPANCIES]
    portfolio = [unquote(url) for url in _urls(paths["rental_homes_portfolio"])]
    assert len(portfolio) == 13
    assert [code for url in portfolio for code in re.findall(r"eq '([^']+)'", url)] == PORTFOLIO_CODES


def test_cbs_home_ownership_homes_path_flattens_and_trims(tmp_path: Path) -> None:
    sql = _discovery_paths()["homes_by_owner"]
    measures = (
        "TotaleWoningvoorraad_1", "Koopwoningen_2", "TotaalHuurwoningen_3", "EigendomNatuurlijkePersonen_4",
        "EigendomWoningcorporaties_5", "EigendomBVSEnNVS_6", "EigendomOverigeRechtspersonen_7", "EigendomOnbekend_8",
    )
    regions = ("NL01  ", "LD01  ", "PV27  ", "CR23  ", "GM0457")
    rows_by_url = {
        url: [
            {
                "ID": i, "StatusVanBewoning": code, "RegioS": region, "Perioden": "2026JJ00",
                # Weesp (GM0457) no longer exists in 2026.
                **{name: None if region == "GM0457" else n * 5 for n, name in enumerate(measures, 1)},
            }
            for i, region in enumerate(regions)
        ]
        for url, code in zip(_urls(sql), OCCUPANCIES)
    }

    records = _records(sql, tmp_path, rows_by_url)
    assert list(records[0]) == list(_tables()["homes_by_owner"]["columns_hint"])
    assert len(records) == 20
    assert {(r["region_code"], r["region_type"]) for r in records} == {
        ("NL01", "country"), ("LD01", "part_of_country"), ("PV27", "province"),
        ("CR23", "corop"), ("GM0457", "municipality"),
    }
    first = next(r for r in records if r["region_code"] == "NL01" and r["occupancy_code"] == "A059383")
    assert list(first.values())[5:] == [5, 10, 15, 20, 25, 30, 35, 40]
    assert first["year"] == 2026
    assert {r["homes"] for r in records if r["region_code"] == "GM0457"} == {None}


def test_cbs_home_ownership_landlord_labels_match_between_tables(tmp_path: Path) -> None:
    paths = _discovery_paths()
    portfolio_sql = paths["rental_homes_portfolio"]
    portfolio = _records(
        portfolio_sql,
        tmp_path,
        {
            url: [
                {"ID": 0, "PortefeuilleVerhuurder": code, "RegioS": "NL01  ", "Perioden": "2026JJ00",
                 "VoorraadHuurwoningen_1": 5}
                for code in re.findall(r"eq '([^']+)'", unquote(url))
            ]
            for url in _urls(portfolio_sql)
        },
    )
    [landlords_url] = _urls(paths["landlords"])
    landlords = _records(
        paths["landlords"],
        tmp_path,
        {
            landlords_url: [
                {"ID": 0, "EigenarenVanHuurwoningen": code, "Perioden": "2026JJ00", "EigenarenHuurwoningen_1": 5}
                # An unknown new code must stay in the output, without a label.
                for code in [*LANDLORD_CODES, "A999999"]
            ]
        },
    )

    assert list(portfolio[0]) == list(_tables()["rental_homes_portfolio"]["columns_hint"])
    assert list(landlords[0]) == list(_tables()["landlords"]["columns_hint"])
    homes_labels = {r["portfolio_code"]: (r["owner_type"], r["portfolio_size"]) for r in portfolio}
    landlord_labels = {r["landlord_code"]: (r["owner_type"], r["portfolio_size"]) for r in landlords}
    assert landlord_labels.pop("A999999") == (None, None)
    assert len(set(homes_labels.values())) == 26
    assert [homes_labels[c] for c in PORTFOLIO_CODES] == [landlord_labels[c] for c in LANDLORD_CODES]
    assert homes_labels["T001757"] == ("all", "all")
    assert homes_labels["A069714"] == ("natural_person", "3-9")
    assert homes_labels["A069722"] == ("housing_association", "15000+")
    assert homes_labels["A069728"] == ("company", "1000+")
    assert homes_labels["A069735"] == ("other_legal_entity", "unknown")


def test_cbs_home_ownership_rent_and_codes_paths(tmp_path: Path) -> None:
    paths = _discovery_paths()
    [rent_url] = _urls(paths["rent_increase"])
    row = {"ID": 0, "RegioS": "GM0363", "Perioden": "2026JJ00", "HuurverhogingInclusiefHuurharmonisatie_1": 4.3,
           "HuurverhogingExclusiefHuurharmonisatie_2": 3.6}
    [record] = _records(paths["rent_increase"], tmp_path, {rent_url: [row]})
    assert list(record) == list(_tables()["rent_increase"]["columns_hint"])
    assert (record["region_type"], record["rent_increase_pct"], record["rent_increase_same_tenant_pct"]) == (
        "municipality", 4.3, 3.6,
    )

    urls = _urls(paths["home_ownership_codes"])
    codes = _records(
        paths["home_ownership_codes"],
        tmp_path,
        {url: [{"Key": "NL01  ", "Title": url.split("/")[-1].split("?")[0], "Description": ""}] for url in urls},
    )
    assert list(codes[0]) == list(_tables()["home_ownership_codes"]["columns_hint"])
    assert {(r["dimension"], r["code"], r["title"]) for r in codes} == {
        ("region_code", "NL01", "RegioS"),
        ("occupancy_code", "NL01", "StatusVanBewoning"),
        ("portfolio_code", "NL01", "PortefeuilleVerhuurder"),
        ("landlord_code", "NL01", "EigenarenVanHuurwoningen"),
    }


def test_cbs_home_ownership_warnings_cover_pitfalls() -> None:
    tables = _tables()
    homes = "\n".join(tables["homes_by_owner"]["warnings"])
    portfolio = "\n".join(tables["rental_homes_portfolio"]["warnings"])

    assert "T001742" in homes
    assert "second homes" in homes
    assert "2026-12-24" in homes
    assert "NULL counts in the years it did not exist" in homes
    assert "portfolio_size = 'all'" in portfolio
    assert "Join the two tables on year, owner_type and portfolio_size" in portfolio
