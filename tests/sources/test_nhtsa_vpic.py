from __future__ import annotations

from pathlib import Path

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")


def test_nhtsa_vpic_declares_vehicle_product_information_facades() -> None:
    registry = load_registry(REGISTRY_PATH)
    source = next(source for source in registry["sources"] if source["id"] == "nhtsa.vpic")
    tables = {table["id"]: table for table in source["tables"]}
    makes = tables["vehicle_makes"]
    models = tables["vehicle_models_aston_martin_2024"]
    makes_validation = makes["validations"][0]
    models_validation = models["validations"][0]
    metadata = "\n".join(
        [
            source["name"],
            source["authority"],
            source["attribution"],
            makes["description"],
            models["description"],
            "\n".join(makes.get("ask_for", [])),
            "\n".join(models.get("ask_for", [])),
            "\n".join(makes.get("warnings", [])),
            "\n".join(models.get("warnings", [])),
            "\n".join(makes.get("columns_hint", {}).values()),
            "\n".join(models.get("columns_hint", {}).values()),
            makes_validation["direct_sql"],
            makes_validation["odd_sql"],
            models_validation["direct_sql"],
            models_validation["odd_sql"],
            source["discovery"]["discover_sql"],
        ]
    ).casefold()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["authority"] == "National Highway Traffic Safety Administration, U.S. Department of Transportation"
    assert source["license_url"] == "https://www.nhtsa.gov/about-nhtsa/terms-use"
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["release"]["latest"] == {
        "method": "static-vpic-api-sample",
        "url": "https://vpic.nhtsa.dot.gov/api/",
    }
    assert source["discovery"]["namespace"] == "odd.nhtsa_vpic.latest"
    assert "'sql' AS reader" in source["discovery"]["discover_sql"]
    assert "getallmakes?format=csv" in source["discovery"]["discover_sql"]
    assert "GetModelsForMakeIdYear/makeId/440/modelyear/2024?format=json" in source["discovery"]["discover_sql"]

    assert makes["ref"] == "odd.nhtsa_vpic.latest.vehicle_makes"
    assert models["ref"] == "odd.nhtsa_vpic.latest.vehicle_models_aston_martin_2024"
    assert makes_validation["id"] == makes["ref"]
    assert models_validation["id"] == models["ref"]
    assert "FROM read_csv_auto('https://vpic.nhtsa.dot.gov/api/vehicles/getallmakes?format=csv')" in makes_validation[
        "direct_sql"
    ]
    assert "FROM odd.nhtsa_vpic.latest.vehicle_makes" in makes_validation["odd_sql"]
    assert "read_json_auto('https://vpic.nhtsa.dot.gov/api/vehicles/GetModelsForMakeIdYear/makeId/440/modelyear/2024?format=json')" in models_validation[
        "direct_sql"
    ]
    assert "FROM odd.nhtsa_vpic.latest.vehicle_models_aston_martin_2024" in models_validation["odd_sql"]

    for fragment in [
        "vehicle product information",
        "manufacturer product-information submissions",
        "make id",
        "model year",
        "fixed validation smoke sample",
        "parameterized table arguments",
        "automated traffic rate control",
        "aston martin",
    ]:
        assert fragment in metadata
