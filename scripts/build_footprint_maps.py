"""Build the local SVG paths and searchable catalog from the two pinned npm archives."""

import argparse
import hashlib
import json
import math
import tarfile
from collections import defaultdict
from pathlib import Path

OUTPUT = Path(__file__).resolve().parents[1] / "frontend/assets/footprints"
CITY_ALIASES = {
    "110000": ["京城"], "310000": ["申城"], "320100": ["金陵"],
    "430100": ["星城"], "440100": ["羊城"], "510100": ["蓉城"],
}


def packaged_json(archive, name):
    with tarfile.open(archive) as package:
        return json.load(package.extractfile("package/" + name))


def rings(geometry):
    coordinates = geometry["coordinates"]
    if geometry["type"] == "Polygon":
        return coordinates
    assert geometry["type"] == "MultiPolygon"
    return [ring for polygon in coordinates for ring in polygon]


def taiwan_counties(archive):
    topology = packaged_json(archive, "counties-10t.json")
    sx, sy = topology["transform"]["scale"]
    tx, ty = topology["transform"]["translate"]
    arcs = []
    for deltas in topology["arcs"]:
        x = y = 0
        points = []
        for dx, dy in deltas:
            x += dx
            y += dy
            points.append((tx + sx * x, ty + sy * y))
        arcs.append(points)
    simplified = str.maketrans("臺連縣蘭雲園義門東蓮屏澎", "台连县兰云园义门东莲屏澎")
    for geometry in topology["objects"]["counties"]["geometries"]:
        props = geometry["properties"]
        outlines = []
        polygons = geometry["arcs"] if geometry["type"] == "MultiPolygon" else [geometry["arcs"]]
        for polygon in polygons:
            for ring in polygon:
                points = []
                for index in ring:
                    arc = arcs[index] if index >= 0 else reversed(arcs[~index])
                    points.extend(list(arc)[1:] if points else arc)
                outlines.append(points)
        yield ("tw-" + props["COUNTYCODE"], props["COUNTYNAME"].translate(simplified),
               [props["COUNTYNAME"], props["COUNTYENG"]], outlines)


def save(name, value):
    (OUTPUT / name).write_text(json.dumps(value, ensure_ascii=False, separators=(",", ":")) + "\n", encoding="utf-8")


def projection(records):
    points = [point for _, outlines in records for ring in outlines for point in ring]
    xs, ys = zip(*points)
    west, east, south, north = min(xs), max(xs), min(ys), max(ys)
    aspect = math.cos(math.radians((north + south) / 2))
    scale = min(940 / ((east - west) * aspect), 600 / (north - south))
    offset_x = (1000 - (east - west) * aspect * scale) / 2
    offset_y = (660 - (north - south) * scale) / 2
    def project(x, y):
        return ((x-west)*aspect*scale+offset_x, (north-y)*scale+offset_y)
    return project


def city_anchor(outlines):
    # Use the main polygon, not the bounding box of scattered coastal islands.
    def signed_area(ring):
        return sum(x*v - u*y for (x, y), (u, v) in zip(ring, ring[1:]))

    main = max(outlines, key=lambda ring: abs(signed_area(ring)))
    south, north = min(y for x, y in main), max(y for x, y in main)
    best = None
    for fraction in (.5, .4, .6, .3, .7):
        y = south + fraction * (north-south)
        def crossings(rings):
            return sorted(x+(y-b)*(u-x)/(v-b) for ring in rings
                          for (x,b),(u,v) in zip(ring,ring[1:]) if (b > y) != (v > y))
        xs = crossings(outlines)
        main_xs = crossings([main])
        for left, right in zip(xs[::2], xs[1::2]):
            x = (left+right)/2
            if any(a <= x <= b for a,b in zip(main_xs[::2],main_xs[1::2])):
                score = (right-left) * (1-abs(.5-fraction))
                if best is None or score > best[0]:
                    best = (score, x, y)
    return best[1:] if best else main[0]


def save_shapes(name, records, project):
    paths = {}
    for code, outlines in records:
        parts = []
        for ring in outlines:
            pixels = ["%.1f,%.1f" % project(x, y) for x, y in ring]
            parts.append("M" + " ".join(pixels) + "Z")
        paths[code] = "".join(parts)
    save(name + ".json", paths)


def map_frame(points, project, padding=4):
    xs, ys = zip(*(project(x, y) for x, y in points))
    return [round(v, 2) for v in (min(xs)-padding, min(ys)-padding,
                                  max(xs)-min(xs)+2*padding, max(ys)-min(ys)+2*padding)]


def build(china, taiwan):
    OUTPUT.mkdir(parents=True, exist_ok=True)
    provinces, cities = {}, {}
    layers = defaultdict(list)
    for level in ("provinces", "prefectures"):
        for feature in packaged_json(china, level + ".json")["features"]:
            props = feature["properties"]
            code, name = props["id"], props["地名"]
            if level == "provinces":
                provinces[code] = name
                layer = "national"
            else:
                if code == "710000":
                    continue
                layer = code[:2] + "0000"
                cities[code] = {"name": name, "province": layer, "aliases": [props["name"], *CITY_ALIASES.get(code, [])]}
            layers[layer].append((code, rings(feature["geometry"])))
    for code, name, aliases, outlines in taiwan_counties(taiwan):
        cities[code] = {"name": name, "province": "710000", "aliases": aliases}
        layers["710000"].append((code, outlines))
    national = projection(layers["national"])
    frames = {}
    for layer, records in layers.items():
        project = projection(records)
        save_shapes(layer, records, project)
        if layer != "national":
            for code, outlines in records:
                anchor = city_anchor(outlines)
                cities[code]["national"] = [round(v, 2) for v in national(*anchor)]
                cities[code]["local"] = [round(v, 2) for v in project(*anchor)]
        points = [point for _, outlines in records for ring in outlines for point in ring]
        if layer in ("national", "460000"):
            # Display the southern islands at a separate scale while keeping all boundaries.
            frames[layer] = {"main": map_frame((p for p in points if p[1] >= 17), project),
                             "inset": map_frame([(105, 25), (125, 3)], project, 1)}
        else:
            frames[layer] = {"main": map_frame(points, project)}
    save("catalog.json", {"provinces": provinces, "cities": dict(sorted(cities.items())), "frames": frames})


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("china", type=Path)
    parser.add_argument("taiwan", type=Path)
    args = parser.parse_args()
    for archive, digest in (
        (args.china, "4d2a0654a978e45ff02f7306fe85ff14210510471e7e3391ad59c05b370f1cb6"),
        (args.taiwan, "861743ce829706c9de417693b4680c3f0f5c9c52b94da3be4ea7a7e5d5f6ef32"),
    ):
        if hashlib.sha256(archive.read_bytes()).hexdigest() != digest:
            parser.error(f"Unexpected dataset version: {archive}")
    build(args.china, args.taiwan)
