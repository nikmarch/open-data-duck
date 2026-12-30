from __future__ import annotations

from pathlib import Path

import pytest

from odd.registry import load_registry

REGISTRY_PATH = Path("registry/sources.yml")

# Tables that return rows Eurostat does not license for commercial reuse, with the country codes to leave out.
RESTRICTED_COUNTRIES = {
    "odd.eurostat_aact.latest.eaa_current_prices": ("UK",),
    "odd.eurostat_apro.latest.livestock_cattle": ("UK", "XK"),
    "odd.eurostat_apro.latest.meat_slaughtering": ("UK", "XK"),
    "odd.eurostat_apro.latest.dairy_products": ("UK",),
    "odd.eurostat_hicp.latest.hicp_monthly": ("UK", "XK", "US"),
    "odd.eurostat_hicp.latest.hicp_item_weights": ("UK", "XK", "US"),
    "odd.eurostat_hpi.latest.house_price_index_quarterly": ("UK",),
    "odd.eurostat_hpi.latest.house_price_index_annual": ("UK",),
    "odd.eurostat_hpi.latest.house_sales_annual": ("UK",),
    "odd.eurostat_hpi.latest.owner_occupied_housing_quarterly": ("UK",),
}


@pytest.mark.parametrize(("ref", "countries"), RESTRICTED_COUNTRIES.items())
def test_license_warning_names_the_countries_to_leave_out(ref: str, countries: tuple[str, ...]) -> None:
    tables = {table["ref"]: table for source in load_registry(REGISTRY_PATH)["sources"] for table in source["tables"] if "ref" in table}
    warning = next(text for text in tables[ref]["warnings"] if text.startswith("License limit:"))
    assert "commercial" in warning
    for country in countries:
        assert f"'{country}'" in warning
