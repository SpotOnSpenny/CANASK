"""One-off builder for static/assets/municipal_geo.json (the Municipal Reports map).

Run locally (not in-container), from the project root:

    python data_viz/build_municipal_geo.py [--ottawa <ons.geojson> [<workbook.xlsx> ...]]
                                           [--winnipeg <neighbourhoods.geojson>]

The Municipal Reports page draws ONE map in one projection and zooms it from Canada to a
province to a city, so everything it draws is projected here once (Lambert conformal conic, in
kilometres) and written as SVG path data. The committed JSON is the authoritative asset; this
script exists so it can be rebuilt when a city is added or a boundary file changes. A city whose
boundary file is not given keeps the neighbourhoods and views the committed file already has, so
one city can be rebuilt without the others' inputs.

Inputs
- static/assets/geojsons/canada-provinces.geojson (already in the repo): the 13 provinces and
  territories, keyed `properties.code`.
- --ottawa <ons.geojson>: Ottawa's neighbourhood boundaries, the Ottawa Neighbourhood Study
  "Gen 3" layer (ArcGIS service GEN3_OTT_1_3_3, 116 polygons with `ONS_ID` and `ONS_Name`),
  exported as GeoJSON in longitude and latitude. Every Ottawa table that names a neighbourhood
  uses the same ids. Optional workbooks after it (the Open Ottawa and paramedic scrapes): any
  sheet with `neighbourhood_id` and `neighbourhood_name` columns supplies the names as the sources
  now write them; the boundary file's own names are upper case and a little older.
- --winnipeg <neighbourhoods.geojson>: the City of Winnipeg's "Neighbourhoods" table
  (data.winnipeg.ca/resource/8k6x-xxsy.geojson, 237 polygons with `name`). The paramedic tables
  name the same neighbourhoods but their ids are not unique, so a Winnipeg neighbourhood's id is
  its name in lower-case words joined by hyphens (`hood_slug`, the same rule the cleaner uses).

To add a city: a CITIES entry, a reader for its boundary file, and its report on the server
(data_viz/municipal_cities.py).

Output: {"canada": view, "provinces": [{code, name, slug, d, view}], "cities": [{id, name,
province, status, xy, views?}], "hoods": {city id: [{id, name, d, c}]}}. A view is the frame
{cx, cy, w, h, rot} that holds a place once the map is turned by `rot` degrees so that north
points up there. A city's `status` is "report" (it has a page; who may open it is decided by the
server) or "planned".
"""

import json
import math
import pathlib
import re
import sys

HERE = pathlib.Path(__file__).resolve().parent
PROVINCES = HERE / "static" / "assets" / "geojsons" / "canada-provinces.geojson"
OUTPUT = HERE / "static" / "assets" / "municipal_geo.json"

SLUGS = {"ON": "ontario", "MB": "manitoba", "BC": "british-columbia", "AB": "alberta", "SK": "saskatchewan",
         "QC": "quebec", "NB": "new-brunswick", "NS": "nova-scotia", "PE": "prince-edward-island",
         "NL": "newfoundland-and-labrador", "YT": "yukon", "NT": "northwest-territories", "NU": "nunavut"}
OTTAWA = (-75.6972, 45.4215)
WINNIPEG = (-97.1384, 49.8951)

# ---- projection: Lambert conformal conic, standard parallels 49 and 77, origin 49 N 95 W, km ----
R, P1, P2, P0, L0 = 6371.0, math.radians(49), math.radians(77), math.radians(49), math.radians(-95)
N = math.log(math.cos(P1) / math.cos(P2)) / math.log(math.tan(math.pi / 4 + P2 / 2) / math.tan(math.pi / 4 + P1 / 2))
F = math.cos(P1) * math.tan(math.pi / 4 + P1 / 2) ** N / N
RHO0 = R * F / math.tan(math.pi / 4 + P0 / 2) ** N


def project(lon, lat):
    rho = R * F / math.tan(math.pi / 4 + math.radians(lat) / 2) ** N
    theta = N * (math.radians(lon) - L0)
    return rho * math.sin(theta), -(RHO0 - rho * math.cos(theta))   # SVG y grows downward


def north_up(lon, lat):
    """Degrees to turn the map (SVG, clockwise +) so that north points up at this place."""
    x0, y0 = project(lon, lat)
    x1, y1 = project(lon, lat + 0.2)
    return -math.degrees(math.atan2(x1 - x0, -(y1 - y0)))


def rings(geometry):
    polygons = geometry["coordinates"] if geometry["type"] == "MultiPolygon" else [geometry["coordinates"]]
    return [ring for polygon in polygons for ring in polygon]


def path(geometry, digits):
    parts = []
    for ring in rings(geometry):
        points, last = [], None
        for lon, lat in ring:
            x, y = project(lon, lat)
            point = (round(x, digits), round(y, digits))
            if point != last:
                points.append(point)
                last = point
        if len(points) >= 3:
            parts.append("M" + "L".join(f"{x:g},{y:g}" for x, y in points) + "Z")
    return "".join(parts)


def view(lonlats, rot, pad=1.0):
    """The frame {cx, cy, w, h, rot} that holds these places once the map is turned by rot."""
    a = math.radians(rot)
    c, s = math.cos(a), math.sin(a)
    points = [project(lon, lat) for lon, lat in lonlats]
    rx = [x * c - y * s for x, y in points]
    ry = [x * s + y * c for x, y in points]
    mx, my = (min(rx) + max(rx)) / 2, (min(ry) + max(ry)) / 2
    cx, cy = mx * c + my * s, -mx * s + my * c   # back to map coordinates
    return {"cx": round(cx, 2), "cy": round(cy, 2), "w": round((max(rx) - min(rx)) * pad, 2),
            "h": round((max(ry) - min(ry)) * pad, 2), "rot": round(rot, 2)}


def all_points(geometry):
    return [tuple(point) for ring in rings(geometry) for point in ring]


def names_from(workbooks):
    """{neighbourhood id: name} from every sheet that has both columns; later files win."""
    from openpyxl import load_workbook
    names = {}
    for workbook in workbooks:
        book = load_workbook(workbook, read_only=True, data_only=True)
        for sheet in book.worksheets:
            rows = sheet.iter_rows(values_only=True)
            header = next(rows, None) or ()
            if "neighbourhood_id" not in header or "neighbourhood_name" not in header:
                continue
            id_at, name_at = header.index("neighbourhood_id"), header.index("neighbourhood_name")
            for row in rows:
                # The needle table writes names in upper case; keep the mixed-case spelling of the others.
                if row[id_at] is not None and row[name_at] and not str(row[name_at]).isupper():
                    names[int(row[id_at])] = str(row[name_at])
        book.close()
    return names


def hood_slug(name):
    """A neighbourhood's id where its source has no dependable one: its name in lower-case words
    joined by hyphens. data_viz/municipal_spec.py::hood_slug is the same rule (pinned by a test)."""
    return re.sub(r"[^a-z0-9]+", "-", name.casefold()).strip("-")


def simplified(ring, tolerance):
    """The ring with points left out that sit within `tolerance` (km) of the line between the
    points kept around them (Douglas-Peucker on the projected ring)."""
    def keep(points, first, last, kept):
        (x0, y0), (x1, y1) = points[first], points[last]
        length = math.hypot(x1 - x0, y1 - y0) or 1e-12
        far, at = 0.0, None
        for i in range(first + 1, last):
            x, y = points[i]
            off = abs((x1 - x0) * (y0 - y) - (x0 - x) * (y1 - y0)) / length
            if off > far:
                far, at = off, i
        if at is not None and far > tolerance:
            keep(points, first, at, kept)
            kept.add(at)
            keep(points, at, last, kept)
    kept, last = {0, len(ring) - 1}, len(ring) - 1
    middle = max(range(len(ring)), key=lambda i: math.hypot(ring[i][0] - ring[0][0], ring[i][1] - ring[0][1]))
    kept.add(middle)   # a closed ring starts and ends at one point: split it at its far side
    keep(ring, 0, middle, kept)
    keep(ring, middle, last, kept)
    return [ring[i] for i in sorted(kept)]


def hood(hood_id, name, geometry, tolerance=0.0):
    """One neighbourhood: its outline as path data and its centre."""
    parts, projected = [], []
    for ring in rings(geometry):
        points = [project(lon, lat) for lon, lat in ring]
        projected += points
        if tolerance:
            points = simplified(points, tolerance)
        rounded, last = [], None
        for x, y in points:
            point = (round(x, 3), round(y, 3))
            if point != last:
                rounded.append(point)
                last = point
        if len(rounded) >= 3:
            parts.append("M" + "L".join(f"{x:g},{y:g}" for x, y in rounded) + "Z")
    return {"id": hood_id, "name": name, "d": "".join(parts),
            "c": [round(sum(p[0] for p in projected) / len(projected), 3),
                  round(sum(p[1] for p in projected) / len(projected), 3)]}


def ottawa_hoods(ons_path, workbooks):
    names = names_from(workbooks)
    hoods, points = [], []
    for feature in json.loads(pathlib.Path(ons_path).read_text())["features"]:
        points += all_points(feature["geometry"])
        ons_id = int(feature["properties"]["ONS_ID"])
        hoods.append(hood(ons_id, names.get(ons_id, feature["properties"]["ONS_Name"].title()), feature["geometry"]))
    return sorted(hoods, key=lambda n: n["id"]), points


def winnipeg_hoods(boundary_path, _extra=()):
    hoods, points = [], []
    for feature in json.loads(pathlib.Path(boundary_path).read_text())["features"]:
        points += all_points(feature["geometry"])
        name = feature["properties"]["name"].strip()
        hoods.append(hood(hood_slug(name), name, feature["geometry"], tolerance=0.004))
    if len({n["id"] for n in hoods}) != len(hoods):
        raise ValueError("two Winnipeg neighbourhoods share an id")
    return sorted(hoods, key=lambda n: n["id"]), points


# id -> (name, province, (lon, lat) of its centre, half-width and half-height of the "central" view
# in degrees as (west/east, south, north), the reader of its boundary file: (path, extra files)
# -> (neighbourhoods, every boundary point))
CITIES = {
    "ottawa": ("Ottawa", "ON", OTTAWA, (0.155, 0.085, 0.075), ottawa_hoods),
    "winnipeg": ("Winnipeg", "MB", WINNIPEG, (0.105, 0.055, 0.055), winnipeg_hoods),
}


def build(inputs):
    """`inputs` = {city id: (boundary file, *extra files)} for the cities to rebuild."""
    canada = json.loads(PROVINCES.read_text())
    provinces, every = [], []
    for feature in canada["features"]:
        points = all_points(feature["geometry"])
        every += points
        lon = sum(p[0] for p in points) / len(points)
        lat = sum(p[1] for p in points) / len(points)
        code = feature["properties"]["code"]
        provinces.append({"code": code, "name": feature["properties"]["name"], "slug": SLUGS[code],
                          "d": path(feature["geometry"], 1), "view": view(points, north_up(lon, lat), 1.12)})

    before = json.loads(OUTPUT.read_text()) if OUTPUT.exists() else {}
    cities_before = {city["id"]: city for city in before.get("cities", [])}
    cities, hoods = [], {}
    for city_id, (name, province, centre, (half_width, south, north), read) in CITIES.items():
        entry = {"id": city_id, "name": name, "province": province, "status": "planned",
                 "xy": [round(v, 2) for v in project(*centre)]}
        if city_id in inputs:
            boundary, *extra = inputs[city_id]
            hoods[city_id], city_points = read(boundary, extra)
            turn = north_up(*centre)
            central = [(centre[0] + dx, centre[1] + dy) for dx in (-half_width, half_width) for dy in (-south, north)]
            entry.update(status="report", views={"whole": view(city_points, turn, 1.08), "central": view(central, turn, 1.0)})
        elif city_id in (before.get("hoods") or {}):
            hoods[city_id] = before["hoods"][city_id]
            entry.update(status="report", views=cities_before[city_id]["views"])
        cities.append(entry)
    return {"canada": view(every, 0, 1.06), "provinces": provinces, "cities": cities, "hoods": hoods}


def _inputs(arguments):
    inputs, city = {}, None
    for argument in arguments:
        if argument.startswith("--"):
            city = argument[2:]
            if city not in CITIES:
                sys.exit(f"unknown city {city!r} (known: {', '.join(CITIES)})")
            inputs[city] = []
        elif city is None:
            sys.exit(__doc__)
        else:
            inputs[city].append(argument)
    if not inputs or any(not files for files in inputs.values()):
        sys.exit(__doc__)
    return inputs


if __name__ == "__main__":
    data = build(_inputs(sys.argv[1:]))
    OUTPUT.write_text(json.dumps(data, separators=(",", ":")) + "\n")
    print(f"{OUTPUT.relative_to(HERE.parent)}: {OUTPUT.stat().st_size:,} bytes, {len(data['provinces'])} provinces, "
          + ", ".join(f"{city}: {len(hoods)} neighbourhoods" for city, hoods in data["hoods"].items()))
