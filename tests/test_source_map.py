import re
from pathlib import Path

from odd.registry_model import load_sources
from odd.registry_renderers import render_site_sources_html
from odd.source_map import REGION_NAMES, count_places, country_total, geography_label, place_keys, shade, world_map

SOURCES = {source.id: source for source in load_sources(Path("registry/sources.yml"))}


def test_every_place_in_the_registry_is_on_the_map() -> None:
    known = set(world_map()["countries"]) | set(REGION_NAMES) | {"GLOBAL"}
    unknown = {source_id: place_keys(source) for source_id, source in SOURCES.items() if not set(place_keys(source)) <= known}
    assert unknown == {}  # a typo such as UK instead of GB lands here


def test_states_and_cities_roll_up_and_count_once() -> None:
    assert place_keys(SOURCES["socrata.chicago.crimes"]) == ["US"]
    assert place_keys(SOURCES["dft.road-safety.collisions"]) == ["GB"]  # England, Scotland, Wales
    assert count_places([SOURCES["dft.road-safety.collisions"]]) == {"GB": 1}
    assert place_keys(SOURCES["arcgis.bts.ntad.rail-network-lines"]) == ["US", "CA", "MX"]


def test_geography_labels_are_readable() -> None:
    assert geography_label(SOURCES["socrata.chicago.crimes"]) == "Chicago (US-IL)"
    assert geography_label(SOURCES["ca_doj.openjustice"]) == "United States of America (US-CA)"
    assert geography_label(SOURCES["ssb.statbank.trade"]) == "Norway"
    assert geography_label(SOURCES["ibge.sidra"]) == "Brazil"  # not the disputed islet that shares its code
    assert geography_label(SOURCES["worldbank.wdi.indicators"]) == "Global"


def test_shades_follow_the_legend_steps() -> None:
    assert [shade(count) for count in (1, 2, 4, 5, 9, 10, 49, 50, 500)] == [0, 1, 1, 2, 2, 3, 3, 4, 4]


def test_map_counts_match_the_cards_the_filter_shows() -> None:
    page = render_site_sources_html(list(SOURCES.values()))
    cards = [places.split() for places in re.findall(r'data-source-places="([^"]+)"', page)]
    assert len(cards) == len(SOURCES)
    options = dict(re.findall(r'<option value="([A-Z]+)">[^<]*\((\d+)\)</option>', page))
    assert {"US", "NO", "SG", "GLOBAL", "EU"} <= set(options)
    for key, count in options.items():
        assert sum(key in places for places in cards) == int(count), key
        assert (f'data-source-place="{key}"' in page) == (key not in {"GLOBAL", *REGION_NAMES}), key
    assert re.search(r'<circle [^>]*data-source-place="SG"', page)  # too small to click without a dot


def test_country_total_skips_global_and_regions() -> None:
    picked = ["socrata.chicago.crimes", "arcgis.bts.ntad.rail-network-lines", "worldbank.wdi.indicators"]
    assert country_total([SOURCES[source_id] for source_id in picked]) == 3  # US, CA, MX


def test_sources_page_shows_catalog_totals() -> None:
    sources = list(SOURCES.values())
    page = render_site_sources_html(sources)
    tables = sum(len(source.tables) for source in sources)
    countries = country_total(sources)
    for total, label in ((len(sources), "sources"), (tables, "tables"), (countries, "countries")):
        assert f"<li><strong>{total:,}</strong> {label}</li>" in page
    assert f"{countries} countries in total" in page
    types = page.split('class="catalog-types"')[1].split("</ul>")[0]
    counts = [int(count.replace(",", "")) for count in re.findall(r"<strong>([\d,]+)</strong>", types)]
    assert sum(counts) == len(sources)
    assert "<li>other " in types.split("</li>")[-2]
    assert "Not on the map" not in page


def test_map_follows_iso_borders() -> None:
    assert {"TW", "HK", "UA", "NO", "FR"} <= set(world_map()["countries"])
