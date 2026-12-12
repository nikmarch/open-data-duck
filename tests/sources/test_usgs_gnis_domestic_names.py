from __future__ import annotations

import re
from pathlib import Path

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
CPP_SOURCE = Path("src/open_data_duck_extension.cpp")


def test_usgs_gnis_domestic_names_pins_the_st_read_layer() -> None:
    registry = load_registry(REGISTRY_PATH)
    source = next(source for source in registry["sources"] if source["id"] == "usgs.gnis.domestic-names")
    table = source["tables"][0]

    assert table["ref"] == "odd.usgs_gnis.latest.domestic_names"
    assert "spatial" in source["requirements"]["duckdb_extensions"]
    assert "'st_read' AS reader" in source["discovery"]["discover_sql"]
    assert "'DomesticNames' AS layer" in source["discovery"]["discover_sql"]
    assert "layer = 'DomesticNames'" in table["validations"][0]["direct_sql"]
    # The GeoPackage layer exposes its geometry as SHAPE; the canary compares
    # columns_hint names against the live schema, so `geom` must not come back.
    assert "SHAPE" in table["columns_hint"]
    assert "geom" not in table["columns_hint"]


def test_replacement_scan_binds_st_read_layer_as_named_argument() -> None:
    """The DuckDB v2.0.0 distribution binder keeps only the `name = expression`
    comparison shape as a named table-function argument in replacement scans.
    FunctionArgument(Identifier("layer"), ...) bound positionally and failed as
    ST_Read(STRING_LITERAL, STRING_LITERAL) for the GNIS GeoPackage facade."""
    source = CPP_SOURCE.read_text(encoding="utf-8")

    layer_block = re.search(
        r'StringUtil::Lower\(table\.reader\) == "st_read"\) \{(?P<body>.*?)\n\t\t\t\}',
        source,
        re.DOTALL,
    )
    assert layer_block is not None
    body = layer_block.group("body")

    assert 'children.emplace_back(Identifier("layer")' not in body
    assert "ExpressionType::COMPARE_EQUAL" in body
    assert 'make_uniq<ColumnRefExpression>(Identifier("layer"))' in body
    assert "ConstantExpression::String(table.layer)" in body
