"""Builder for static/assets/das_city_coords.json — the DAS Explorer's city gazetteer.

The city bubble map needs a lat/lon for every distinct (city, province) pair in the
das_* tables, keyed exactly as the pivot API emits city row keys ("Montréal, QC" —
the DB's verbatim accented spelling). No coordinates exist anywhere else in the app,
so this is a maintained asset: re-run `flask build-das-gazetteer` after monthly DAS
ingests introduce new cities, then commit the refreshed JSON.

Coordinates come from a GeoNames Canada dump (https://download.geonames.org/export/
dump/CA.zip, CC-BY 4.0), matched with normalization (case/accents/punctuation,
St./Ste. ↔ Saint-/Sainte-) applied to BOTH sides at match time only — the emitted
keys always stay verbatim. Populated places win over administrative areas, bigger
population wins within a name. Anything still unmatched is printed for a MANUAL_COORDS
entry; the visible "not shown" indicator on the map keeps the gaps honest meanwhile.
"""

import io
import json
import unicodedata
import zipfile
from pathlib import Path

from data_viz import db
from data_viz.database.models import DasSamples, DasQuant

OUTPUT_DIR = Path(__file__).resolve().parent.parent / "output"
ASSET_PATH = Path(__file__).resolve().parent / "static" / "assets" / "das_city_coords.json"

# GeoNames admin1 codes for Canada are numeric strings, not postal abbreviations.
GEONAMES_ADMIN1 = {
    "01": "AB", "02": "BC", "03": "MB", "04": "NB", "05": "NL", "07": "NS",
    "08": "ON", "09": "PE", "10": "QC", "11": "SK", "12": "YT", "13": "NT", "14": "NU",
}

# Stragglers the GeoNames match can't resolve. Keys are the verbatim DB "City, PR"
# form; values are (lat, lon). Add entries here when the build prints unmatched names.
MANUAL_COORDS = {
    "Akwesasne, ON": (45.033, -74.567),                        # Akwesasne 59, the ON portion
    "Akwesasne, QC": (45.0, -74.643),                      # the QC portion, at Saint-Regis
    "Chandler (Pabos), QC": (48.3494, -64.6793),           # Chandler
    "ChisasibiBaie-James, QC": (53.7833, -78.9),           # Chisasibi
    "Courcelette, QC": (46.8844, -71.4792),                    # hamlet in Saint-Gabriel-de-Valcartier
    "Curve Lake First Nation, ON": (44.483, -78.367),          # Curve Lake First Nation 35
    "Desmarais, AB": (55.9667, -113.85),                   # Wabasca-Desmarais
    "Easterville, MB": (53.1075, -99.8128),                    # south shore of Cedar Lake
    "Enoch Cree Nation 135, AB": (53.4831, -113.7517),         # west of Edmonton
    "Fabreville - Laval, QC": (45.5667, -73.85),           # Fabreville district of Laval
    "Falcon Beach, MB": (49.6848, -95.3223),                   # Whiteshell area, near Falcon Lake
    "Fort William First Nation, ON": (48.3048, -89.2597),      # south of Thunder Bay
    "Fort William, ON": (48.382, -89.2502),                # former city, now part of Thunder Bay
    "Gesgapegiag, QC": (48.2, -65.92),                     # Mi'gmaq community beside Maria
    "Grand Cache, AB": (53.8834, -119.1359),               # Grande Cache
    "Grand Falls/Windsor, NL": (48.9332, -55.6649),        # Grand Falls-Windsor
    "Kangiqsualjjuaq, QC": (58.6833, -65.95),                  # Nunavik, Ungava Bay
    "Kebaowek, QC": (46.7834, -78.9829),               # Eagle Village First Nation, at Kipawa
    "Kettle & Stony Point First Nation, ON": (43.1834, -82.0165),# Kettle Point, Lake Huron
    "Kettle Point First Nation, ON": (43.2, -82.0),            # Kettle and Stony Point, Lake Huron
    "Koostatak, MB": (51.4389, -97.3667),                      # Fisher River Cree Nation
    "Little Grand Rapids, MB": (52.0361, -95.4611),            # Family Lake, near ON border
    "Lundar, MB": (50.6956, -98.0308),                         # Interlake region
    "M'chigeeng First Nation, ON": (45.83, -82.16),    # Manitoulin Island (formerly West Bay)
    "Marius, MB": (50.55, -98.6480),                           # near Sandy Bay, west of Lake Manitoba
    "Medecine Hat, AB": (50.0393, -110.6766),              # Medicine Hat
    "Nelson House, MB": (55.7874, -98.8953),                   # Nisichawayasihk Cree Nation
    "North Bay Po Main, ON": (46.3168, -79.4663),      # postal-outlet form of North Bay
    "Odanak, QC": (46.067, -72.833),                           # Abenaki community, Centre-du-Québec
    "Opaskwayak, MB": (53.845, -101.245),                      # Opaskwayak Cree Nation 21E, at The Pas
    "Ouje-Bougoumou, QC": (49.9257, -74.817),                  # Oujé-Bougoumou: GeoNames lists it only as an area
    "Pessamit, QC": (48.9413, -68.646),                # Innu name; GeoNames has Betsiamites
    "Poplar River, MB": (52.9961, -97.2831),                   # First Nation, east shore Lake Winnipeg
    "Quispamis, NB": (45.4214, -65.9513),                  # Quispamsis
    "Red Earth Creek, AB": (56.5406, -115.2853),               # MD of Opportunity No. 17
    "Rosslyn, ON": (48.37, -89.42),                    # rural community in Oliver Paipoonge
    "Sackville, NS": (44.776, -63.6787),               # Lower Sackville (plain Sackville is NB)
    "Sagamok First Nation, ON": (46.1575, -82.1102),           # north shore of Lake Huron
    "Saint-Gabriel-Brandon, QC": (46.3001, -73.3825),      # Saint-Gabriel (de Brandon), Lanaudiere
    "Saint-Jospeh-De-Beauce, QC": (46.3, -70.8667),        # Saint-Joseph-de-Beauce
    "Saint-Pierre-Ile D'orleans, QC": (46.8828, -71.0752), # Saint-Pierre-de-l'Ile-d'Orleans
    "Saint-Pierre-Île-D'orléans, QC": (46.883, -71.067),       # Île d'Orléans, near Quebec City
    "Salt Spring Island, BC": (48.8066, -123.492),             # Gulf Islands
    "Saltspring Island, BC": (48.8534, -123.5003),         # Ganges, Salt Spring Island
    "Scanterbury, MB": (50.42, -96.46),                # Brokenhead Ojibway Nation area
    "Sheshatshuiu, NL": (53.5187, -60.1459),               # Sheshatshiu
    "St-Antoine-Lavaltrie, QC": (45.8834, -73.2825),       # Lavaltrie
    "St. Rose Du Lac, MB": (51.0594, -99.5241),            # Sainte Rose du Lac
    "Ste-Monique(Mirabel), QC": (45.6501, -74.0825),       # the Mirabel sector, not Sainte-Monique in Lac-Saint-Jean
    "Stevenson Island, MB": (53.8656, -94.6517),               # approximated to Island Lake settlement
    "Tsuu T'ina, AB": (50.967, -114.35),                       # Tsuut'ina Nation, west of Calgary
    "Uashat, QC": (50.2167, -66.4333),                 # Innu community within Sept-Îles
    "Umiujag, QC": (56.533, -76.55),                           # Nunavik, Hudson Bay (Umiujaq)
    "Vegreville Detachment, AB": (53.5002, -112.0518),     # Vegreville
    "Waywayseecappo, MB": (50.72, -100.85),            # First Nation north of Rossburn
    "Wha Ti, NT": (63.1444, -117.2728),                        # Tłı̨chǫ community, Lac La Martre
}


def _norm(name):
    """Matching-only normalization: casefold, strip accents, punctuation → spaces,
    St./Ste. → Saint/Sainte. Never applied to emitted keys."""
    name = unicodedata.normalize("NFD", name)
    name = "".join(c for c in name if not unicodedata.combining(c))
    name = name.casefold().replace("’", "").replace("'", "")  # God's -> gods (GeoNames drops them)
    name = name.replace("-", " ").replace(".", " ")
    tokens = [{"st": "saint", "ste": "sainte"}.get(t, t) for t in name.split()]
    return " ".join(tokens)


def _load_geonames(path):
    """(province, normalized name) → (priority, population, lat, lon). Indexes every
    name variant (name, asciiname, alternatenames); populated places (class P) beat
    admin areas (class A) — municipalities like La Pêche only exist as the latter —
    and within a class the biggest population wins."""
    index = {}
    with zipfile.ZipFile(path) as archive, archive.open("CA.txt") as raw:
        for line in io.TextIOWrapper(raw, encoding="utf-8"):
            fields = line.rstrip("\n").split("\t")
            feature_class = fields[6]
            if feature_class not in ("P", "A"):
                continue
            province = GEONAMES_ADMIN1.get(fields[10])
            if province is None:
                continue
            candidate = (1 if feature_class == "P" else 0, int(fields[14] or 0),
                         float(fields[4]), float(fields[5]))
            names = {fields[1], fields[2], *fields[3].split(",")}
            for name in names:
                if not name:
                    continue
                key = (province, _norm(name))
                if candidate[:2] > index.get(key, (-1, -1))[:2]:
                    index[key] = candidate
    return index


def build_gazetteer(file=None):
    """Regenerate the gazetteer asset from the DB's distinct (city, province) pairs.
    Returns (mapped count, unmatched keys)."""
    path = Path(file) if file else OUTPUT_DIR / "geonames_CA.zip"
    if not path.is_absolute():
        path = OUTPUT_DIR / path
    index = _load_geonames(path)

    pairs = set()
    for model in (DasSamples, DasQuant):  # NPS carries no city column
        pairs.update(db.session.query(model.city, model.province)
                     .filter(model.city.isnot(None), model.province.isnot(None))
                     .distinct().all())

    coords, unmatched = {}, []
    for city, province in sorted(pairs):
        key = f"{city}, {province}"
        if key in MANUAL_COORDS:
            lat, lon = MANUAL_COORDS[key]
        else:
            hit = index.get((province, _norm(city)))
            if hit is None:
                unmatched.append(key)
                continue
            lat, lon = hit[2], hit[3]
        coords[key] = [round(lat, 4), round(lon, 4)]

    ASSET_PATH.write_text(
        json.dumps(coords, ensure_ascii=False, sort_keys=True, indent=0) + "\n",
        encoding="utf-8")
    print(f"{len(coords)} cities mapped ({ASSET_PATH.stat().st_size / 1024:.0f} KB), "
          f"{len(unmatched)} unmatched")
    for key in unmatched:
        print(f"  unmatched: {key}  (add to MANUAL_COORDS)")
    return len(coords), unmatched
