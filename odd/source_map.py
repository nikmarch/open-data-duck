"""World map of sources per country for the generated sources page.

A source counts once in every country it covers. States and cities roll up to the
country part of their ISO 3166-2 code (``US-CA`` -> ``US``). Global and regional
sources are listed beside the map, because counting them in every country would
shade the whole world the same.
"""

from __future__ import annotations

import html
import json
from collections import Counter
from functools import lru_cache
from pathlib import Path
from typing import Any

from odd.registry_model import Source

WORLD_MAP = Path(__file__).resolve().parents[1] / "site" / "assets" / "world-map.json"
REGION_NAMES = {"EU": "European Union", "EUROPE": "Europe"}
# (lowest count, legend label); the index is the shade.
STEPS = ((1, "1"), (2, "2–4"), (5, "5–9"), (10, "10–49"), (50, "50+"))
# Countries smaller than this on the map also get a dot, or nobody could see or click them.
SMALL_AREA = 12.0


@lru_cache(maxsize=1)
def world_map() -> dict[str, Any]:
    return json.loads(WORLD_MAP.read_text(encoding="utf-8"))


def place_keys(source: Source) -> list[str]:
    """Distinct filter keys of a source: country codes, region codes, or ``GLOBAL``."""
    keys = ["GLOBAL" if place["level"] == "global" else str(place["code"]).split("-")[0] for place in source.geography]
    return list(dict.fromkeys(keys))


def place_name(key: str) -> str:
    if key == "GLOBAL":
        return "Global"
    if key in REGION_NAMES:
        return REGION_NAMES[key]
    return world_map()["countries"][key]["name"]


def geography_label(source: Source) -> str:
    """Readable coverage, for example ``Denmark`` or ``Chicago (US-IL)``."""
    labels = []
    for place in source.geography:
        if place["level"] == "global":
            labels.append("Global")
        elif place["level"] == "city":
            labels.append(f"{place['name']} ({place['code']})")
        elif place["level"] == "state":
            labels.append(f"{place_name(place['code'].split('-')[0])} ({place['code']})")
        else:
            labels.append(place_name(place["code"]))
    return ", ".join(labels)


def shade(count: int) -> int:
    return max(index for index, (lowest, _) in enumerate(STEPS) if count >= lowest)


def count_places(sources: list[Source]) -> Counter:
    return Counter(key for source in sources for key in place_keys(source))


def _is_country(key: str) -> bool:
    return key != "GLOBAL" and key not in REGION_NAMES


def _plural(count: int) -> str:
    return f"{count} source{'' if count == 1 else 's'}"


def render_place_options(sources: list[Source]) -> str:
    counts = count_places(sources)
    wide = sorted((key for key in counts if not _is_country(key)), key=lambda key: (key != "GLOBAL", place_name(key)))
    countries = sorted((key for key in counts if _is_country(key)), key=place_name)
    options = ['<option value="" selected>Everywhere</option>']
    options += [f'<option value="{key}">{html.escape(place_name(key))} ({counts[key]})</option>' for key in wide + countries]
    return "".join(options)


def render_source_map(sources: list[Source]) -> str:
    world = world_map()
    counts = count_places(sources)
    shapes, dots = [], []
    for code, country in world["countries"].items():
        count = counts.get(code, 0)
        if not count:
            shapes.append(f'<path d="{country["path"]}"/>')
            continue
        attributes = f'class="has-sources shade-{shade(count)}" data-source-place="{code}"'
        title = f"<title>{html.escape(country['name'])}: {_plural(count)}</title>"
        shapes.append(f'<path {attributes} d="{country["path"]}">{title}</path>')
        if country["area"] < SMALL_AREA:
            x, y = country["center"]
            dots.append(f'<circle {attributes} cx="{x}" cy="{y}" r="4">{title}</circle>')
    legend = "".join(f'<li><span class="shade-{index}"></span>{label}</li>' for index, (_, label) in enumerate(STEPS))
    wide = sorted((key for key in counts if not _is_country(key)), key=lambda key: -counts[key])
    buttons = "".join(
        f'<button type="button" data-source-place="{key}">{html.escape(place_name(key))}: {counts[key]}</button>' for key in wide
    )
    country_total = sum(1 for key in counts if _is_country(key))
    return f"""      <figure class="source-map">
        <svg viewBox="0 0 {world['width']} {world['height']}" role="img" aria-label="World map of sources per country. The Coverage list below has the same counts.">{''.join(shapes)}{''.join(dots)}</svg>
        <figcaption>
          <ul class="source-map-legend" aria-label="Sources per country">{legend}</ul>
          <p>{country_total} countries have their own sources. Click one to filter the list. Not on the map: {buttons}</p>
        </figcaption>
      </figure>"""
