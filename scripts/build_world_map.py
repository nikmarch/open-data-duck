#!/usr/bin/env python3
"""Build site/assets/world-map.json, the country shapes behind the sources map.

Input is a Natural Earth admin-0 GeoJSON file (public domain). Use the Ukraine
point-of-view edition: like ISO 3166-2, it places Crimea (UA-43) in Ukraine.

Example:

  curl -LO https://raw.githubusercontent.com/nvkelso/natural-earth-vector/v5.1.2/geojson/ne_10m_admin_0_countries_ukr.geojson
  python3 scripts/build_world_map.py ne_10m_admin_0_countries_ukr.geojson
"""

from __future__ import annotations

import argparse
import json
import math
from pathlib import Path

WIDTH = 1000.0
TOLERANCE = 0.35  # simplification distance in map units
MIN_AREA = 0.25  # islands smaller than this are dropped, except a country's largest shape
OUTPUT = Path(__file__).resolve().parents[1] / "site" / "assets" / "world-map.json"

Point = tuple[float, float]


def equal_earth(lon: float, lat: float) -> Point:
    """Equal Earth projection (Savric, Patterson, Jenny 2018), y pointing up."""
    a1, a2, a3, a4 = 1.340264, -0.081106, 0.000893, 0.003796
    theta = math.asin(math.sqrt(3) / 2 * math.sin(math.radians(lat)))
    t2 = theta * theta
    t6 = t2**3
    x = 2 * math.sqrt(3) * math.radians(lon) * math.cos(theta) / (3 * (9 * a4 * t6 * t2 + 7 * a3 * t6 + 3 * a2 * t2 + a1))
    return x, theta * (a4 * t6 * t2 + a3 * t6 + a2 * t2 + a1)


X_MAX = equal_earth(180, 0)[0]
Y_TOP = equal_earth(0, 84)[1]
Y_BOTTOM = equal_earth(0, -57)[1]
SCALE = WIDTH / (2 * X_MAX)


def project(lon: float, lat: float) -> Point:
    x, y = equal_earth(lon, lat)
    return (x + X_MAX) * SCALE, (Y_TOP - y) * SCALE


def simplify(points: list[Point]) -> list[Point]:
    """Douglas-Peucker on an open line."""
    keep = {0, len(points) - 1}
    stack = [(0, len(points) - 1)]
    while stack:
        start, end = stack.pop()
        (ax, ay), (bx, by) = points[start], points[end]
        length = math.hypot(bx - ax, by - ay)
        worst, index = 0.0, 0
        for i in range(start + 1, end):
            px, py = points[i]
            if length:
                distance = abs((bx - ax) * (ay - py) - (ax - px) * (by - ay)) / length
            else:
                distance = math.hypot(px - ax, py - ay)
            if distance > worst:
                worst, index = distance, i
        if worst > TOLERANCE:
            keep.add(index)
            stack += [(start, index), (index, end)]
    return [points[i] for i in sorted(keep)]


def ring_area(ring: list[Point]) -> float:
    return abs(sum(x1 * y2 - x2 * y1 for (x1, y1), (x2, y2) in zip(ring, ring[1:]))) / 2


def ring_path(ring: list[Point]) -> str:
    middle = len(ring) // 2  # a closed ring has no ends, so simplify it as two halves
    line = simplify(ring[: middle + 1])[:-1] + simplify(ring[middle:])[:-1]
    if len(line) < 3:
        return ""
    return "M" + "L".join(f"{x:.1f} {y:.1f}" for x, y in line) + "Z"


def build(geojson: dict) -> dict:
    rings: dict[str, list[list[Point]]] = {}
    names: dict[str, tuple[float, str]] = {}
    for feature in geojson["features"]:
        properties = feature["properties"]
        code = properties.get("ISO_A2_EH")
        if not code or code in ("-99", "AQ"):
            continue
        geometry = feature["geometry"]
        polygons = geometry["coordinates"] if geometry["type"] == "MultiPolygon" else [geometry["coordinates"]]
        projected = [[project(p[0], p[1]) for p in ring] for polygon in polygons for ring in polygon]
        rings.setdefault(code, []).extend(projected)
        # Several features can share a code (Brazil and a disputed islet); the largest one names it.
        names[code] = max(names.get(code, (0.0, "")), (max(map(ring_area, projected)), properties["NAME_EN"]))

    countries = {}
    for code in sorted(rings):
        ordered = sorted(rings[code], key=ring_area, reverse=True)
        largest = ordered[0]
        xs, ys = [p[0] for p in largest], [p[1] for p in largest]
        kept = [ring for ring in ordered if ring is largest or ring_area(ring) >= MIN_AREA]
        countries[code] = {
            "name": names[code][1],
            "path": "".join(ring_path(ring) for ring in kept),
            "center": [round((min(xs) + max(xs)) / 2, 1), round((min(ys) + max(ys)) / 2, 1)],
            "area": round(sum(ring_area(ring) for ring in kept), 1),
        }
    height = round((Y_TOP - Y_BOTTOM) * SCALE)
    return {"source": "Natural Earth 5.1.2 (public domain)", "width": int(WIDTH), "height": height, "countries": countries}


def main() -> int:
    parser = argparse.ArgumentParser(description="Build the world map shapes for the sources page")
    parser.add_argument("geojson", type=Path)
    parser.add_argument("--output", type=Path, default=OUTPUT)
    args = parser.parse_args()
    world = build(json.loads(args.geojson.read_text(encoding="utf-8")))
    args.output.write_text(json.dumps(world, ensure_ascii=False, indent=0) + "\n", encoding="utf-8")
    print(f"{len(world['countries'])} countries, {args.output.stat().st_size // 1024} KB")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
