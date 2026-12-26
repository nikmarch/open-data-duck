"""`api:` registry contract for open_data_api_query tables (issue #1427)."""

from __future__ import annotations

import copy
from pathlib import Path

import pytest
import yaml

from odd.extension_registry import source_to_extension_dict
from odd.registry import validate_registry
from odd.registry_model import Source

SCHEMA = Path("schema/source.schema.json")
FIXTURE = Path("registry/sources/aaa.open-data-duck-where-pushdown-fixture.yml")


def _fixture() -> dict:
    return yaml.safe_load(FIXTURE.read_text(encoding="utf-8"))


def _errors(tmp_path: Path, source: dict) -> list[str]:
    (tmp_path / "sources").mkdir(exist_ok=True)
    (tmp_path / "sources" / "fixture.yml").write_text(yaml.safe_dump(source, sort_keys=False), encoding="utf-8")
    return [error.format() for error in validate_registry(tmp_path / "sources", SCHEMA)]


def _api_table(source: dict) -> dict:
    return source["tables"][0]


def test_fixture_api_table_is_valid(tmp_path: Path) -> None:
    assert _errors(tmp_path, _fixture()) == []


def test_api_requires_pushed_filter(tmp_path: Path) -> None:
    source = _fixture()
    del _api_table(source)["pushed_filter"]
    assert any("pushed_filter: is required when api is present" in error for error in _errors(tmp_path, source))


@pytest.mark.parametrize("placeholder", ["{missing}", "{date:middle}", "{missing:min}"])
def test_api_placeholders_must_name_declared_filters(tmp_path: Path, placeholder: str) -> None:
    source = _fixture()
    _api_table(source)["api"]["path"] += f"&x={placeholder}"
    errors = _errors(tmp_path, source)
    assert any(f"{placeholder} names no declared api filter" in error for error in errors), errors


@pytest.mark.parametrize("placeholder", ["{date}", "{date:min}", "{date:max}", "{name}"])
def test_api_column_placeholders_naming_declared_filters_are_valid(tmp_path: Path, placeholder: str) -> None:
    source = _fixture()
    _api_table(source)["api"]["path"] += f"&x={placeholder}"
    assert _errors(tmp_path, source) == []


def test_where_placeholder_only_for_sql_like_dialects(tmp_path: Path) -> None:
    source = _fixture()
    _api_table(source)["api"]["dialect"] = "sdmx"
    assert any("{where} is only for fiscaldata, odata, socrata dialects" in error for error in _errors(tmp_path, source))


def test_api_path_needs_a_placeholder(tmp_path: Path) -> None:
    source = _fixture()
    _api_table(source)["api"]["path"] = "https://example.com/resource/x.csv"
    assert any("api.path" in error for error in _errors(tmp_path, source))


def test_socrata_template_must_not_page_itself(tmp_path: Path) -> None:
    source = _fixture()
    _api_table(source)["api"]["path"] += "&$limit=10"
    assert any("must not set $limit" in error for error in _errors(tmp_path, source))


def _odata_fixture() -> dict:
    source = _fixture()
    api = _api_table(source)["api"]
    api["dialect"] = "odata"
    api["path"] = "https://api-query-fixture.invalid/odata/Fixture.csv?$select=id,name,date&$filter={where}&$orderby=id"
    return source


def test_odata_fixture_is_valid(tmp_path: Path) -> None:
    assert _errors(tmp_path, _odata_fixture()) == []


@pytest.mark.parametrize("parameter", ["$top", "$skip"])
def test_odata_template_must_not_page_itself(tmp_path: Path, parameter: str) -> None:
    source = _odata_fixture()
    _api_table(source)["api"]["path"] += f"&{parameter}=10"
    assert any(f"must not set {parameter}" in error for error in _errors(tmp_path, source))


def test_odata_template_must_carry_orderby(tmp_path: Path) -> None:
    source = _odata_fixture()
    _api_table(source)["api"]["path"] = "https://api-query-fixture.invalid/odata/Fixture.csv?$filter={where}"
    assert any("must set $orderby" in error for error in _errors(tmp_path, source))


@pytest.mark.parametrize("version", ["v3", "v4"])
def test_odata_version_is_v3_or_v4(tmp_path: Path, version: str) -> None:
    source = _odata_fixture()
    _api_table(source)["api"]["version"] = version
    assert _errors(tmp_path, source) == []
    _api_table(source)["api"]["version"] = "v2"
    assert _errors(tmp_path, source)


def test_version_is_only_for_odata(tmp_path: Path) -> None:
    source = _fixture()
    _api_table(source)["api"]["version"] = "v4"
    assert any("api.version: is only for the odata dialect" in error for error in _errors(tmp_path, source))


def test_api_filter_names_may_be_camel_case(tmp_path: Path) -> None:
    """OData services name fields in camelCase (OpenFEMA yearOfLoss); the filter key is the facade column."""
    source = _odata_fixture()
    api = _api_table(source)["api"]
    api["filters"]["lossYear"] = {"type": "integer"}
    api["columns"]["lossYear"] = "BIGINT"
    assert _errors(tmp_path, source) == []
    api["filters"]["loss-year"] = {"type": "integer"}
    assert _errors(tmp_path, source)


def _fiscaldata_fixture() -> dict:
    source = _fixture()
    api = _api_table(source)["api"]
    api["dialect"] = "fiscaldata"
    api["path"] = "https://api-query-fixture.invalid/services/api/fiscal_service/v1/fixture?format=csv&filter={where}&sort=id"
    return source


def test_fiscaldata_fixture_is_valid(tmp_path: Path) -> None:
    assert _errors(tmp_path, _fiscaldata_fixture()) == []


@pytest.mark.parametrize("parameter", ["page%5Bsize%5D", "page%5Bnumber%5D", "page[size]", "page[number]"])
def test_fiscaldata_template_must_not_page_itself(tmp_path: Path, parameter: str) -> None:
    source = _fiscaldata_fixture()
    _api_table(source)["api"]["path"] += f"&{parameter}=10"
    assert any(f"must not set {parameter}" in error for error in _errors(tmp_path, source))


def test_fiscaldata_template_must_carry_sort(tmp_path: Path) -> None:
    source = _fiscaldata_fixture()
    _api_table(source)["api"]["path"] = "https://api-query-fixture.invalid/services/api/fiscal_service/v1/fixture?format=csv&filter={where}"
    assert any("must set sort" in error for error in _errors(tmp_path, source))


def test_fiscaldata_rejects_version(tmp_path: Path) -> None:
    source = _fiscaldata_fixture()
    _api_table(source)["api"]["version"] = "v4"
    assert any("api.version: is only for the odata dialect" in error for error in _errors(tmp_path, source))


def test_api_filter_types_are_a_closed_list(tmp_path: Path) -> None:
    source = _fixture()
    _api_table(source)["api"]["filters"]["name"] = {"type": "string"}
    assert _errors(tmp_path, source)


def test_api_filters_must_be_columns_when_columns_are_declared(tmp_path: Path) -> None:
    source = _fixture()
    _api_table(source)["api"]["filters"]["ward"] = {"type": "integer"}
    assert any("ward is not in api.columns" in error for error in _errors(tmp_path, source))


def _sdmx_fixture() -> dict:
    source = _fixture()
    api = _api_table(source)["api"]
    api["dialect"] = "sdmx"
    api["path"] = "https://api-query-fixture.invalid/sdmx/2.1/data/FLOW/M.{name}?startPeriod={date:min}&endPeriod={date:max}&format=SDMX-CSV"
    api["filters"] = {"name": {"type": "text", "default": ""}, "date": {"type": "period"}}
    return source


def test_sdmx_fixture_is_valid(tmp_path: Path) -> None:
    assert _errors(tmp_path, _sdmx_fixture()) == []


def test_sdmx_requires_declared_columns(tmp_path: Path) -> None:
    source = _sdmx_fixture()
    del _api_table(source)["api"]["columns"]
    assert any("api.columns: is required for the sdmx dialect" in error for error in _errors(tmp_path, source))


def test_sdmx_key_filters_are_not_timestamps(tmp_path: Path) -> None:
    source = _sdmx_fixture()
    _api_table(source)["api"]["filters"]["date"] = {"type": "timestamp"}
    assert any("api.filters.date: sdmx keys and periods are text, integer, date or period, not timestamp" in error for error in _errors(tmp_path, source))


@pytest.mark.parametrize("default", ["", "*", "TOTAL", "EA+DE"])
def test_sdmx_slot_defaults_may_be_wildcards_or_code_lists(tmp_path: Path, default: str) -> None:
    source = _sdmx_fixture()
    _api_table(source)["api"]["filters"]["name"]["default"] = default
    assert _errors(tmp_path, source) == []


def test_extension_registry_keeps_sdmx_empty_default() -> None:
    source = Source.from_mapping(copy.deepcopy(_sdmx_fixture()))
    api = source_to_extension_dict(source)["tables"][0]["api"]
    assert api["dialect"] == "sdmx"
    assert api["filters"]["name"] == {"type": "text", "default": ""}
    assert api["filters"]["date"] == {"type": "period"}


def test_extension_registry_keeps_api_column_order() -> None:
    source = Source.from_mapping(copy.deepcopy(_fixture()))
    api = source_to_extension_dict(source)["tables"][0]["api"]
    assert api["columns"] == [["id", "BIGINT"], ["name", "VARCHAR"], ["date", "TIMESTAMP"]]
    assert api["filters"]["date"] == {"type": "timestamp", "required": True}
