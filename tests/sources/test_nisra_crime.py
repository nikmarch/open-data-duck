from __future__ import annotations

import json
from pathlib import Path

import duckdb
import pytest

from odd.registry import load_registry


API = "https://ws-data.nisra.gov.uk/public/api.restful/PxStat.Data.Cube_API.ReadDataset"
DISTRICT_URL = f"{API}/PRCLGD/CSV/1.0/en"
WARD_URL = f"{API}/PRCWARD/JSON-stat/2.0/en"
# Published rows; the file has a UTF-8 BOM, CRLF line ends and quotes every cell.
DISTRICT_CSV = (
    '"STATISTIC","Statistic Label","TLIST(A1)","Financial year","LGD2014","Local Government District",'
    '"crmclass","Crime classification","UNIT","VALUE"\r\n'
    '"allcrime","All crimes recorded by the police","2025/26","2025/26","N92000002","Northern Ireland",'
    '"15","Criminal damage","number","13332"\r\n'
    '"allcrime","All crimes recorded by the police","2025/26","2025/26","N92000002","Northern Ireland",'
    '"8","Theft - domestic burglary","number",""\r\n'
)


def _source() -> dict:
    registry = load_registry(Path("registry/sources.yml"))
    return next(source for source in registry["sources"] if source["id"] == "nisra.crime")


def _readers(con: duckdb.DuckDBPyConnection) -> dict[str, str]:
    rows = con.execute(_source()["discovery"]["discover_sql"]).fetchall()
    assert {row[1] for row in rows} == {"sql"}
    return {row[0]: row[2] for row in rows}


def _ward_cube() -> dict:
    # Labels are deliberately out of index order: position comes from index alone.
    return {
        "id": ["STATISTIC", "TLIST(A1)", "Ward2014", "crmclassward"],
        "size": [1, 2, 3, 2],
        "dimension": {
            "STATISTIC": {"category": {"index": ["allcrime"], "label": {"allcrime": "All crimes"}}},
            "TLIST(A1)": {"category": {"index": ["2024/25", "2025/26"], "label": {"2024/25": "2024/25", "2025/26": "2025/26"}}},
            "Ward2014": {
                "category": {
                    "index": ["N08000101", "N08000102", "N92000002"],
                    "label": {"N92000002": "Northern Ireland", "N08000102": "Aldergrove", "N08000101": "Abbey"},
                }
            },
            "crmclassward": {"category": {"index": ["2", "All"], "label": {"All": "All crimes", "2": "Theft - burglary"}}},
        },
        "value": [float(n) for n in range(11)] + [None],
    }


def _read_ward(cube: dict, tmp_path: Path) -> duckdb.DuckDBPyConnection:
    con = duckdb.connect()
    sql = _readers(con)["recorded_crime_by_ward"]
    assert WARD_URL in sql
    sample = tmp_path / "ward.json"
    sample.write_text(json.dumps(cube))
    return con.execute(sql.replace(WARD_URL, str(sample)))


def test_source_is_ogl_and_skips_the_empty_head_response() -> None:
    source = _source()
    assert source["license_url"] == "https://www.nisra.gov.uk/crown-copyright"
    assert "Open Government Licence v3.0" in source["attribution"]
    assert source["discovery"]["force_download"] is True


def test_district_reader_renames_columns_and_keeps_missing_values_null(tmp_path: Path) -> None:
    con = duckdb.connect()
    sql = _readers(con)["recorded_crime_by_district"]
    assert DISTRICT_URL in sql
    sample = tmp_path / "district.csv"
    sample.write_bytes(DISTRICT_CSV.encode("utf-8-sig"))
    result = con.execute(sql.replace(DISTRICT_URL, str(sample)))
    assert [column[0] for column in result.description] == list(_source()["tables"][0]["columns_hint"])
    assert result.fetchall() == [
        ("2025/26", "N92000002", "Northern Ireland", "15", "Criminal damage", 13332),
        ("2025/26", "N92000002", "Northern Ireland", "8", "Theft - domestic burglary", None),
    ]


def test_ward_reader_decodes_every_cell_in_row_major_order(tmp_path: Path) -> None:
    result = _read_ward(_ward_cube(), tmp_path)
    assert [column[0] for column in result.description] == list(_source()["tables"][1]["columns_hint"])
    wards = [("N08000101", "Abbey"), ("N08000102", "Aldergrove"), ("N92000002", "Northern Ireland")]
    classes = [("2", "Theft - burglary"), ("All", "All crimes")]
    keys = [(year, *ward, *crime) for year in ("2024/25", "2025/26") for ward in wards for crime in classes]
    assert sorted(result.fetchall(), key=str) == sorted(
        [(*key, value) for key, value in zip(keys, [*range(11), None], strict=True)], key=str
    )


@pytest.mark.parametrize("change", ["order", "length"])
def test_ward_reader_fails_when_the_cube_layout_changes(change: str, tmp_path: Path) -> None:
    cube = _ward_cube()
    if change == "order":
        cube["id"][1:3] = ["Ward2014", "TLIST(A1)"]
    else:
        cube["value"].pop()
    with pytest.raises(duckdb.Error, match="unexpected PRCWARD cube layout"):
        _read_ward(cube, tmp_path).fetchall()


def test_tables_warn_about_totals_and_series_breaks() -> None:
    district, ward = (" ".join(table["warnings"]) for table in _source()["tables"])
    assert "All is the total" in district
    assert "Burglary changed in 2017/18" in district
    assert "Class codes do not match" in ward
