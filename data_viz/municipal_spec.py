###########################################################################################
#          Municipal reports: the words a city's report is written in (no imports)          #
# A city report is described, not coded: data_viz/municipal_cities.py holds one CityReport  #
# per city, built from the pieces below. data_viz/municipal.py turns it into the page's     #
# payload, and static/js/municipal.js draws whatever the payload describes.                 #
#                                                                                           #
# Also here: the vocabulary the cleaners (data_viz/municipal_cleaners.py) write and the     #
# page reads. It lives in this module so a page request never imports pandas.               #
###########################################################################################

import re
from dataclasses import dataclass

# ---- geo types of the facts ----
CITY_GEO_TYPE = "city"
NEIGHBOURHOOD_GEO_TYPE = "ons_neighbourhood"                 # geo = the Ottawa Neighbourhood Study id
WINNIPEG_NEIGHBOURHOOD_GEO_TYPE = "winnipeg_neighbourhood"   # geo = hood_slug(the neighbourhood's name)
HEALTH_REGION_GEO_TYPE = "health_region"
PROVINCE_GEO_TYPE = "province"
KILOGRAMS = "kilograms"                        # data_type of a weight; only this page reads it
AGE_DIMENSION = "age_group"
GENDER_DIMENSION = "gender"

# ---- Ottawa ----
OTTAWA = "Ottawa"
OTTAWA_REPORT = "municipal_report"
OPH_SOURCE = "Ottawa Public Health"
PARAMEDIC_SOURCE = "Ottawa Paramedic Service"

# ---- Winnipeg ----
WINNIPEG = "Winnipeg"
MANITOBA = "Manitoba"
WINNIPEG_REPORT = "municipal_report"
WFPS_SOURCE = "Winnipeg Fire Paramedic Service"
MANITOBA_HEALTH_SOURCE = "Manitoba Health"
# The substances a Winnipeg paramedic crew can record, as the source spells them -> the metric
# their patients are counted under.
WFPS_SUBSTANCE_METRICS = {
    "Opioids": "paramedic_patients_opioids",
    "Crystal Meth": "paramedic_patients_crystal_meth",
    "Cocaine": "paramedic_patients_cocaine",
    "Alcohol": "paramedic_patients_alcohol",
    "Marijuana": "paramedic_patients_cannabis",
}
WFPS_NALOXONE_METRIC = "paramedic_naloxone_patients"


def hood_slug(name):
    """A neighbourhood's id where its source has no dependable one: its name in lower-case words
    joined by hyphens. data_viz/build_municipal_geo.py::hood_slug is the same rule, so a fact's
    geo matches the map's id (tests/unit/test_municipal_units.py pins both)."""
    return re.sub(r"[^a-z0-9]+", "-", name.casefold()).strip("-")


@dataclass(frozen=True)
class Source:
    """Where a figure comes from, as the page cites it. `file` is the registered source it is read
    from (its "last checked" date), or "das" for the seized-drug data."""
    who: str
    what: str
    url: str
    cadence: str
    file: str
    via: str | None = None


@dataclass(frozen=True)
class Series:
    """One line or set of bars: a metric at one grain. It is the city's own figure unless
    `geo_type` / `geo` say otherwise (a health region or the province, for context)."""
    source: str
    metric: str
    grain: str
    data_type: str = "counts"
    geo_type: str = CITY_GEO_TYPE
    geo: str | None = None


@dataclass(frozen=True)
class Measure:
    """A series as the page presents it. `color` is one of the stylesheet's shades (--s-<color>)
    and belongs to the measure's domain: "harm", "supply" or "int"."""
    key: str
    name: str
    unit: str
    domain: str
    color: str
    series: str
    src: str
    sub: str | None = None
    short: str | None = None
    bars: bool = False
    layer: str | None = None      # the map layer its "Show on the map" opens


@dataclass(frozen=True)
class Basis:
    """One way a neighbourhood figure can be read. `unit` may hold {years}, the length of the
    window the source publishes."""
    key: str
    label: str
    unit: str
    data_type: str = "counts"


@dataclass(frozen=True)
class Layer:
    """One map layer: a metric by neighbourhood. Three kinds:
    - a window (default): the single multi-year figure the source publishes. `period` names a
      window whose own dates are not to be shown (a rolling window: "latest 12 months"); the newest
      stored window is drawn either way;
    - `timed`: a monthly series sent whole, so any month or year can be shown;
    - `timed` with a `floor`: a monthly series added up on the server for each period on offer,
      with a count under the floor withheld (the months themselves are never sent). No city uses
      one today. Before one does: the periods on offer overlap (the latest 12 months and each
      calendar year), so a withheld count can be worked out by subtracting one published total
      from another. The floor is not a guarantee until the periods stop overlapping."""
    key: str
    label: str
    short: str
    src: str            # the city's source entry
    source: str
    metric: str
    bases: tuple
    note: str
    domain: str
    timed: bool = False
    floor: int = 0
    period: str = ""

    def __post_init__(self):
        # The three kinds read different fields (municipal._layer_block), so a combination that
        # belongs to none of them is refused here instead of being ignored there: a floor on a
        # layer that is not `timed` would never be applied, and its small counts would be sent.
        if self.floor < 0:
            raise ValueError(f"layer {self.key}: a floor cannot be negative")
        if self.floor and not self.timed:
            raise ValueError(f"layer {self.key}: a floor needs timed=True (only a monthly series is added up "
                             "on the server)")
        if self.floor and len(self.bases) != 1:
            raise ValueError(f"layer {self.key}: a layer with a floor has one basis, its count")
        if self.period and self.timed:
            raise ValueError(f"layer {self.key}: `period` names a window; a timed layer offers its own periods")


@dataclass(frozen=True)
class Breakdown:
    """A measure split by age group and gender, for each period on offer."""
    key: str
    label: str
    unit: str
    src: str
    source: str
    metric: str


@dataclass(frozen=True)
class Section:
    """A headed block of a tab. `das` = True: only for a reader who gets the seized-drug data;
    False: only for one who does not; None: for everyone. `dot` names a measure whose colour marks
    the heading."""
    heading: str
    items: tuple = ()
    sub: str | None = None
    dot: str | None = None
    das: bool | None = None


@dataclass(frozen=True)
class Tab:
    """A data tab. `layer` is what the map shows while it follows this tab ("" = nothing here is
    published by neighbourhood; None = leave the map as it is). `ranged` adds the time-span
    control."""
    key: str
    label: str
    domain: str
    sections: tuple
    ranged: bool = False
    layer: str | None = None


# ---- what a section can hold (plain dicts: they go to the page as they are) ----

def chart(measure, height=150, ranged=False, scrub=None):
    """A time chart of a measure. `ranged`: it follows the tab's time-span control. `scrub`: the
    map layer that shows the month under the pointer."""
    return {"type": "chart", "measure": measure, "height": height, "ranged": ranged, "scrub": scrub}


def hood_chart(layer, measure, name, sub, hint, height=140):
    """The selected neighbourhood's own monthly series of a `timed` layer. `name` holds {name}."""
    return {"type": "hood_chart", "layer": layer, "measure": measure, "name": name, "sub": sub, "hint": hint,
            "height": height}


def pyramid(levels, notes=()):
    """The surveillance pyramid: (label, measure key) from the top down, weekly measures only."""
    return {"type": "pyramid", "levels": [list(level) for level in levels], "notes": list(notes)}


def ranking():
    """What was identified most often in the seized-drug exhibits."""
    return {"type": "ranking"}


def breakdown(*keys):
    """The age-and-gender chart, offering these breakdowns."""
    return {"type": "breakdown", "keys": list(keys)}


def note(strong, text):
    return {"type": "note", "strong": strong, "text": text}


def hint(text):
    return {"type": "hint", "text": text}


def pending(*rows):
    """(what, why it is not here) rows."""
    return {"type": "pending", "rows": [list(row) for row in rows]}


@dataclass(frozen=True)
class CityReport:
    slug: str           # the page's key and the Visuals scope its access row sits under
    name: str
    geo: str            # the city-wide facts' geo
    report: str         # the access row's visual id
    hood_geo_type: str  # the geo type of its neighbourhood facts
    hood_id: object     # a neighbourhood fact's geo -> the id the map file uses (int or str)
    das_city: tuple     # (city, province code) as the DAS data spells them
    files: tuple        # the registered sources the report is read from
    sources: dict       # key -> Source
    series: dict        # key -> Series: only what the page draws
    measures: tuple     # every Measure a tab or the overview names ("das" = the seized-drug data)
    lead: tuple         # the measures of the overview and the aligned timeline, in order
    range_measure: str  # the weekly measure the time-span control is anchored to
    tabs: tuple
    layers: tuple
    about: tuple        # (what it is used for, measure key) or (what, source key, layer key)
    summary: str        # the line under the city's name in the list of places
    overview_note: tuple   # (strong, text) under the overview table
    credits: tuple      # who published the data, in a sentence: (without, with) the seized-drug data
    disclaimer: str
    breakdowns: tuple = ()
    age_groups: tuple = ()   # (label, (the source's bands...)) from youngest to oldest
    genders: tuple = ()      # the genders charted, as the source spells them
