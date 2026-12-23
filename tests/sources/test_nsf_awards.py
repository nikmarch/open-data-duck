from __future__ import annotations

import re
from pathlib import Path

import duckdb

from odd.registry import load_registry
from odd.source_coverage import source_categories


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "nsf.awards"
NAMESPACE = "odd.nsf.latest"
TABLE_REF = "odd.nsf.latest.awards"
API_URL = (
    "https://api.nsf.gov/services/v1/awards.json?awardeeStateCode=AK"
    "&dateStart=01/01/2025&dateEnd=12/31/2025&rpp=25"
    "&printFields=id,title,agency,transType,awardeeName,awardeeCity,awardeeStateCode,perfStateCode,"
    "ueiNumber,piFirstName,piLastName,dirAbbr,divAbbr,fundProgramName,cfdaNumber,"
    "fundsObligatedAmt,estimatedTotalAmt,date,startDate,expDate,abstractText"
)
COLUMNS = [
    "id", "title", "agency", "trans_type", "awardee_name", "awardee_city", "awardee_state_code",
    "perf_state_code", "uei_number", "pi_first_name", "pi_last_name", "directorate", "division",
    "fund_program_name", "cfda_number", "funds_obligated_amt", "estimated_total_amt",
    "award_date", "start_date", "exp_date", "abstract_text",
]
# Contact fields the API carries but the facade must never expose.
CONTACT_FIELDS = ("piEmail", "poEmail", "poPhone", "awardeePhone", "pi_email", "po_email")
BLOCKED_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
    "getvariable", "current_setting", "duckdb_settings", "duckdb_secrets",
}


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _discovery_rows() -> list[tuple]:
    discover_sql = _source()["discovery"]["discover_sql"]
    return duckdb.connect().execute(discover_sql.rstrip().rstrip(";")).fetchall()


def _award(**overrides: object) -> dict[str, object]:
    award: dict[str, object] = {
        "id": "2421881",
        "title": "Supporting Oceanographic Research Missions Aboard the Research Vessel Sikuliaq",
        "agency": "NSF",
        "transType": "Cooperative Agreement",
        "awardeeName": "University of Alaska Fairbanks Campus",
        "awardeeCity": "FAIRBANKS",
        "awardeeStateCode": "AK",
        "perfStateCode": "AK",
        "ueiNumber": "FDLEQSJ8FF63",
        "piFirstName": "Gabriel",
        "piLastName": "Matthias",
        "piEmail": "pi@example.edu",
        "dirAbbr": "RICC",
        "divAbbr": "RIRI",
        "fundProgramName": "OCEANOGRAPHIC TECHNICAL SERVCE, Oceanographic CybrinfraCybrsec",
        "cfdaNumber": "47.050, 47.074",
        "fundsObligatedAmt": "3364870",
        "estimatedTotalAmt": "8391592",
        "date": "04/02/2025",
        "startDate": "04/01/2025",
        "expDate": "03/31/2030",
        "abstractText": "Ship operations.",
    }
    award.update(overrides)
    return award


def _fixture(tmp_path: Path, awards: list[dict]) -> Path:
    import json

    path = tmp_path / "awards.json"
    envelope = {"response": {"award": awards, "metadata": {"offset": 0, "rpp": 25, "totalCount": len(awards)}}}
    path.write_text(json.dumps(envelope))
    return path


def test_nsf_awards_is_a_keyless_public_domain_api_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["authority"].startswith("U.S. National Science Foundation")
    assert source["license_url"] == "https://www.nsf.gov/policies/digital"
    assert "U.S. Government works" in source["attribution"]
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert "auth" not in source
    assert source["release"]["latest"]["url"] == "https://api.nsf.gov/services/v1/awards.json"
    assert source["discovery"]["namespace"] == NAMESPACE


def test_nsf_awards_table_is_a_fixed_bounded_sample_facade() -> None:
    source = _source()
    assert [table["id"] for table in source["tables"]] == ["awards"]
    table = source["tables"][0]

    assert table["ref"] == TABLE_REF
    assert table["rows_basis"] == "sample"
    assert table["rows_estimate"] == 23
    assert list(table["columns_hint"]) == COLUMNS
    assert all(isinstance(item, str) for item in table["ask_for"])
    assert all(isinstance(item, str) for item in table["warnings"])
    assert any("25 awards per request" in item and "3,000 results" in item for item in table["warnings"])
    assert any("fixed bounded sample" in item for item in table["warnings"])
    assert any("printFields" in item for item in table["warnings"])
    assert any("nih.exporter.projects" in item for item in table["warnings"])


def test_nsf_awards_validation_pair_reads_the_same_bounded_url() -> None:
    table = _source()["tables"][0]
    assert len(table["validations"]) == 1
    validation = table["validations"][0]
    discover_sql = _source()["discovery"]["discover_sql"]

    assert validation["id"] == TABLE_REF
    assert validation["release"] == "latest"
    assert validation["source_release_floats"] is True
    assert validation["compare"] == "exact"
    assert validation["order_by"] == ["id"]
    assert validation["limit"] == 10

    assert f"read_json('{API_URL}')" in validation["direct_sql"]
    assert f"read_json(''{API_URL}'')" in discover_sql
    assert "unnest(response.award)" in validation["direct_sql"]
    assert "unnest(response.award)" in discover_sql
    assert f"FROM {TABLE_REF}" in validation["odd_sql"]
    assert "ORDER BY id" in validation["odd_sql"]
    assert "LIMIT 10" in validation["odd_sql"]
    # The same six columns, same casts, on both sides.
    for column in ("id", "title", "awardee_name", "awardee_state_code", "funds_obligated_amt", "award_date"):
        assert column in validation["odd_sql"]
        assert column in validation["direct_sql"]
    assert "TRY_CAST(a.fundsObligatedAmt AS BIGINT)" in validation["direct_sql"]
    assert "try_strptime(a.date, '%m/%d/%Y')" in validation["direct_sql"]


def test_nsf_awards_never_exposes_contact_fields() -> None:
    source = _source()
    table = source["tables"][0]
    validation = table["validations"][0]
    for sql in (validation["direct_sql"], validation["odd_sql"], source["discovery"]["discover_sql"]):
        for field in CONTACT_FIELDS:
            assert field not in sql
    for field in CONTACT_FIELDS:
        assert field not in table["columns_hint"]
    assert any("piEmail" in item for item in table["warnings"])


def test_nsf_awards_discover_sql_passes_native_sql_validator() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]
    tokens = set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower()))
    assert not tokens & BLOCKED_TOKENS
    assert ";" not in discover_sql.rstrip().rstrip(";")

    rows = _discovery_rows()
    assert [(row[0], row[1]) for row in rows] == [("awards", "sql")]
    path = rows[0][2]
    assert path.startswith("SELECT a.id AS id")
    assert f"read_json('{API_URL}')" in path
    assert ";" not in path
    path_tokens = set(re.findall(r"[A-Za-z0-9_]+", path.lower()))
    assert not path_tokens & BLOCKED_TOKENS


def test_nsf_awards_facade_sql_flattens_the_award_envelope(tmp_path: Path) -> None:
    fixture = _fixture(
        tmp_path,
        [
            _award(),
            _award(
                id="2538642",
                title="EAGER- Strengthening the Geoscience Community",
                transType="Standard Grant",
                awardeeName="University of Alaska Southeast Juneau Campus",
                awardeeCity="JUNEAU",
                dirAbbr="GEO",
                divAbbr="GCP",
                fundProgramName="Integrat & Collab Ed & Rsearch",
                cfdaNumber="47.050",
                fundsObligatedAmt="210841",
                estimatedTotalAmt="299167",
                date="09/08/2025",
                startDate="10/01/2024",
                expDate="09/30/2027",
                abstractText=None,
                perfStateCode=None,
            ),
        ],
    )
    path = _discovery_rows()[0][2].replace(API_URL, fixture.as_posix())
    con = duckdb.connect()

    described = con.execute(f"DESCRIBE {path}").fetchall()
    assert [row[0] for row in described] == COLUMNS
    types = dict((row[0], row[1]) for row in described)
    assert types["funds_obligated_amt"] == "BIGINT"
    assert types["estimated_total_amt"] == "BIGINT"
    assert types["award_date"] == "DATE"
    assert types["start_date"] == "DATE"
    assert types["exp_date"] == "DATE"
    assert "pi_email" not in types

    rows = con.execute(
        f"SELECT id, trans_type, awardee_name, directorate, funds_obligated_amt, estimated_total_amt, "
        f"award_date, start_date, exp_date, abstract_text, perf_state_code FROM ({path}) ORDER BY id"
    ).fetchall()
    assert len(rows) == 2
    first, second = rows
    assert first[0] == "2421881"
    assert first[1] == "Cooperative Agreement"
    assert first[3] == "RICC"
    assert first[4] == 3364870
    assert first[5] == 8391592
    assert str(first[6]) == "2025-04-02"
    assert str(first[7]) == "2025-04-01"
    assert str(first[8]) == "2030-03-31"
    assert first[9] == "Ship operations."
    assert second[0] == "2538642"
    assert second[4] == 210841
    assert str(second[6]) == "2025-09-08"
    assert second[9] is None
    assert second[10] is None


def test_nsf_awards_facade_sql_tolerates_text_amounts_and_bad_dates(tmp_path: Path) -> None:
    fixture = _fixture(tmp_path, [_award(fundsObligatedAmt="n/a", estimatedTotalAmt="", date="not a date")])
    path = _discovery_rows()[0][2].replace(API_URL, fixture.as_posix())
    row = duckdb.connect().execute(
        f"SELECT funds_obligated_amt, estimated_total_amt, award_date, start_date FROM ({path})"
    ).fetchone()
    assert row is not None
    assert row[0] is None
    assert row[1] is None
    assert row[2] is None
    assert str(row[3]) == "2025-04-01"


def test_nsf_awards_source_coverage_classifies_the_prefix() -> None:
    import yaml

    coverage = yaml.safe_load(Path("docs/source-coverage.yml").read_text())
    assert coverage["classify"]["nsf."] == "us-national"
    assert source_categories("nsf.awards")[0] == "science-culture"
