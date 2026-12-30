from __future__ import annotations

from pathlib import Path

import duckdb

from odd.registry import load_registry
from odd.source_coverage import classify_source, load_plan, source_categories


SOURCE_ID = "small_arms_survey.gvd.violent-deaths"
CSV_URL = "https://zenodo.org/records/8215006/files/2023_gvdDatabase_1_0_country.csv"


def _source() -> dict:
    registry = load_registry(Path("registry/sources.yml"))
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def test_source_is_cc_by_and_pinned_to_the_2023_zenodo_version() -> None:
    source = _source()
    [table] = source["tables"]
    assert source["license_url"] == "https://creativecommons.org/licenses/by/4.0/"
    assert "10.5281/zenodo.8215006" in source["attribution"]
    assert source["release"]["latest"]["url"] == CSV_URL
    assert source["discovery"]["namespace"] == "odd.small_arms_survey.x2023"
    assert table["ref"] == "odd.small_arms_survey.x2023.violent_deaths"


def test_source_is_classified_as_global_conflict_humanitarian() -> None:
    plan = load_plan(Path("docs/source-coverage.yml"))
    assert classify_source(SOURCE_ID, source_categories(SOURCE_ID), plan.classify) == ("conflict-humanitarian", "global")


def test_reader_renames_population_to_victim_sex_and_keeps_missing_sources_null(tmp_path: Path) -> None:
    source = _source()
    con = duckdb.connect()
    [(name, reader, sql, _layer, _options)] = con.execute(source["discovery"]["discover_sql"]).fetchall()
    assert (name, reader) == ("violent_deaths", "sql")
    assert CSV_URL in sql

    sample = tmp_path / "sample.csv"
    sample.write_text(
        '"year","country_code","country_name","country_region","country_subregion","population","indicator","mechanism",'
        '"count","rate","count_population","source_name","source_url","entry_comment"\n'
        '2004,"ABW","Aruba","Americas","Caribbean","Male","Homicide intentional","All",2,4.25,47028,'
        '"UN Office On Drugs and Crime","https://dataunodc.un.org","Data collected and/or validated in the 2009 update."\n'
        '2021,"ABW","Aruba","Americas","Caribbean","Female","Violent death","Firearm",0,0,56330,'
        ',,"Data estimated in the 2023 update."\n'
    )
    result = con.execute(f"SELECT * FROM ({sql.replace(CSV_URL, str(sample))}) ORDER BY year")

    [table] = source["tables"]
    assert [column[0] for column in result.description] == list(table["columns_hint"])
    assert result.fetchall() == [
        (2004, "ABW", "Aruba", "Americas", "Caribbean", "Male", "Homicide intentional", "All", 2, 4.25, 47028,
         "UN Office On Drugs and Crime", "https://dataunodc.un.org", "Data collected and/or validated in the 2009 update."),
        (2021, "ABW", "Aruba", "Americas", "Caribbean", "Female", "Violent death", "Firearm", 0, 0.0, 56330,
         None, None, "Data estimated in the 2023 update."),
    ]
