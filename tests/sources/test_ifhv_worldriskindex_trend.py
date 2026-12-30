from __future__ import annotations

from pathlib import Path

import duckdb

from odd.registry import load_registry
from odd.source_coverage import classify_source, load_plan, source_categories


SOURCE_ID = "ifhv.worldriskindex.trend"
CSV_URL = (
    "https://data.humdata.org/dataset/1efb6ee7-051a-440f-a2cf-e652fecccf73/resource/"
    "3a2320fa-41b4-4dda-a847-3f397d865378/download/worldriskindex-trend.csv"
)


def _source() -> dict:
    registry = load_registry(Path("registry/sources.yml"))
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def test_source_is_cc_by_and_classified_as_global() -> None:
    source = _source()
    assert source["license_url"] == "https://creativecommons.org/licenses/by/4.0/"
    assert "CC BY 4.0" in source["attribution"]
    assert source["release"]["latest"] == {"method": "static-url", "url": CSV_URL}

    plan = load_plan(Path("docs/source-coverage.yml"))
    categories = source_categories(SOURCE_ID)
    assert classify_source(SOURCE_ID, categories, plan.classify) == ("weather-climate-hazards", "global")


def test_reader_renames_scores_and_reads_every_indicator_as_double(tmp_path: Path) -> None:
    con = duckdb.connect()
    [(name, reader, sql, _layer, _options)] = con.execute(_source()["discovery"]["discover_sql"]).fetchall()
    assert (name, reader) == ("trend", "sql")

    # AI_04a_Base holds whole numbers, which auto-detect would type as BIGINT.
    sample = tmp_path / "sample.csv"
    sample.write_text(
        '"WRI.Country","ISO3.Code","Year","W","E","V","S","C","A","S_01","C_01","A_01",'
        '"EI_01a_Norm","EI_01_Norm","SI_10_Base","CI_01a_Base","AI_04a_Base"\n'
        '"Philippines","PHL",2025,46.69,40.76,53.49,48.04,57.31,55.58,55.06,60.63,65.95,78.25,73.63,50.06,22892928.73,71\n'
    )
    assert CSV_URL in sql
    result = con.execute(sql.replace(CSV_URL, str(sample)))

    columns = [(column[0], str(column[1])) for column in result.description]
    assert columns == [
        ("country", "VARCHAR"),
        ("iso3", "VARCHAR"),
        ("year", "INTEGER"),
        ("wri", "DOUBLE"),
        ("exposure", "DOUBLE"),
        ("vulnerability", "DOUBLE"),
        ("susceptibility", "DOUBLE"),
        ("lack_of_coping", "DOUBLE"),
        ("lack_of_adaptation", "DOUBLE"),
        ("S_01", "DOUBLE"),
        ("C_01", "DOUBLE"),
        ("A_01", "DOUBLE"),
        ("EI_01a_Norm", "DOUBLE"),
        ("EI_01_Norm", "DOUBLE"),
        ("SI_10_Base", "DOUBLE"),
        ("CI_01a_Base", "DOUBLE"),
        ("AI_04a_Base", "DOUBLE"),
    ]
    assert result.fetchall() == [
        (
            "Philippines", "PHL", 2025, 46.69, 40.76, 53.49, 48.04, 57.31, 55.58,
            55.06, 60.63, 65.95, 78.25, 73.63, 50.06, 22892928.73, 71.0,
        )
    ]


def test_warnings_flag_the_repeated_2026_rows_and_the_2006_outlier() -> None:
    [table] = _source()["tables"]
    warnings = "\n".join(table["warnings"])
    assert "2026 is not new data" in warnings
    assert "2006 is an outlier" in warnings
