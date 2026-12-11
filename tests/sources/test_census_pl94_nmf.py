from __future__ import annotations

from pathlib import Path

from odd.registry_model import Source, load_sources


REGISTRY_PATH = Path("registry/sources.yml")


def census_pl94_nmf_source() -> Source:
    return next(source for source in load_sources(REGISTRY_PATH) if source.id == "census.pl94-nmf")


def test_census_pl94_nmf_validation_projects_declared_contract_columns() -> None:
    source = census_pl94_nmf_source()
    table = source.tables[0]
    validation = table["validations"][0]

    expected_columns = set(table["columns_hint"])
    assert expected_columns == {"geocode", "query_name", "sign", "hhgq", "votingage", "hispanic", "cenrace"}

    for sql in (validation["direct_sql"], validation["odd_sql"]):
        assert "count(*)" not in sql.casefold()
        assert "row_count" not in sql
        assert "first_geocode" not in sql
        assert "query_names" not in sql
        for column in expected_columns:
            assert column in sql
