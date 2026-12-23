###########################################################################################
#                       Municipal reports: the serve side of a city's page                  #
# A city report is one page built from many measures. Its figures are ordinary DataPoints   #
# (written by data_viz/municipal_cleaners.py). What a city's page holds is described in     #
# data_viz/municipal_cities.py (one CityReport each, in the words of municipal_spec.py);    #
# this module reads the facts that description names and sends both to the page, whose      #
# script (static/js/municipal.js) draws whatever it is sent and knows no city.              #
#                                                                                           #
# Access is ONE Visuals row per city, under the city's own scope key (app_config/visuals/   #
# onOttawa.json, mbWinnipeg.json), exactly like the DAS Explorer's: it carries visibility + #
# group grants, is checked here on the page and on the API, and gates the nav link through  #
# accessible_provinces. The seized-drug part is the DAS data, so it is added only for a     #
# viewer who may also open the DAS Explorer.                                                #
###########################################################################################

import calendar
import datetime
import logging
from collections import defaultdict, namedtuple

from sqlalchemy import func

from data_viz.database import db
from data_viz.database.models import (DasDrugCodes, DasSampleDrugs, DasSamples, DataPoints, DataSources,
                                      Visuals)

from data_viz.municipal_cities import CITIES, OTTAWA_CITY, WINNIPEG_CITY   # noqa: F401 (the cities, re-exported)
from data_viz.municipal_spec import (   # noqa: F401 (the cleaners' vocabulary, re-exported)
    AGE_DIMENSION, CITY_GEO_TYPE, GENDER_DIMENSION, KILOGRAMS, NEIGHBOURHOOD_GEO_TYPE, OPH_SOURCE, OTTAWA,
    OTTAWA_REPORT, PARAMEDIC_SOURCE, Basis, CityReport, Layer, Series)

logger = logging.getLogger(__name__)

_MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]
DAS_TOP_SUBSTANCES = 8
DAS_WINDOW_MONTHS = 12
# Drug codes the DAS code list gives no display name for.
_DAS_NAMES = {"PFLFENT": "para-Fluorofentanyl"}



# --------------------------------------------------------------------------------------- #
# Access
# --------------------------------------------------------------------------------------- #

def report_access_allowed(user, city):
    """Whether this viewer may open a city's report: the standard per-visual rule, asked of the
    city's one access row. Enforced on the page and on the API, not only by hiding the link."""
    from data_viz.visual_query import allowed_visuals
    return any(visual.name == city.report for visual in allowed_visuals(user, city.slug))


def open_cities(user):
    """The cities whose report this viewer may open, in page order."""
    return [city for city in CITIES.values() if report_access_allowed(user, city)]


# --------------------------------------------------------------------------------------- #
# Payload
# --------------------------------------------------------------------------------------- #

# One fact as the page reads it. `value` is None for a count the source holds back; `dim` / `dim2`
# are the age group and gender of a fact that is split by them.
Fact = namedtuple("Fact", "geo period value dim dim2")


def _number(value):
    """A fact's value for the page: a number, or None for a count the source holds back (the
    suppressed marker is text only)."""
    if value is None:
        return None
    return int(value) if value.is_integer() else value


def _month_name(key):
    return f"{_MONTHS[int(key[5:7]) - 1]} {key[:4]}"


def _window_label(key):
    """("2021 to 2025", 5) or ("Nov 2025 to Oct 2026", None): how a window reads, and how many
    years it spans when it is made of whole years."""
    first, last = key.split("/")
    if len(first) == 4:
        return f"{first} to {last}", int(last) - int(first) + 1
    return f"{_month_name(first)} to {_month_name(last)}", None


def _city_facts(city, user):
    """(every fact the report draws, whether a source was withheld from this viewer). The facts are
    keyed (source name, metric, geo type, grain, data type, split by age and gender?) -> [Fact]. A
    source under a data sharing agreement the viewer is outside of is left out, whatever the access
    row says."""
    from data_viz.auth.restricted import uncovered_source_ids
    specs = [*city.series.values(), *city.layers, *city.breakdowns]
    names = {spec.source for spec in specs}
    uncovered = uncovered_source_ids(user)
    rows = DataSources.query.filter(DataSources.name.in_(names)).all()
    sources = {source.id: source.name for source in rows if source.id not in uncovered}
    withheld = len(sources) < len(rows)
    facts = defaultdict(list)
    if not sources:
        return facts, withheld
    # The city's own figures, plus the other places a series names (a health region, the province).
    places = {(CITY_GEO_TYPE, city.geo)} | {(spec.geo_type, spec.geo or city.geo) for spec in city.series.values()}
    rows = db.session.query(
        DataPoints.data_source_id, DataPoints.data_metric, DataPoints.geo_type, DataPoints.geo,
        DataPoints.time_frame_type, DataPoints.time_frame, DataPoints.data_type, DataPoints.data_value,
        DataPoints.dimension_value, DataPoints.dimension2_value,
    ).filter(DataPoints.data_source_id.in_(sources),
             DataPoints.geo_type.in_({geo_type for geo_type, _ in places} | {city.hood_geo_type}),
             DataPoints.data_metric.in_({spec.metric for spec in specs}))
    for source_id, metric, geo_type, geo, grain, period, data_type, value, dim, dim2 in rows:
        if geo_type != city.hood_geo_type and (geo_type, geo) not in places:
            continue
        facts[(sources[source_id], metric, geo_type, grain, data_type, dim is not None)].append(
            Fact(geo, period, _number(value), dim, dim2))
    return facts, withheld


def _series_points(city, spec, facts):
    geo = spec.geo or city.geo
    return sorted([fact.period, fact.value]
                  for fact in facts.get((spec.source, spec.metric, spec.geo_type, spec.grain, spec.data_type, False), [])
                  if fact.geo == geo)


def _months(city, spec, facts):
    """The months the city-wide count of a metric covers, in order: what its periods are cut from."""
    return sorted(fact.period for fact in facts.get((spec.source, spec.metric, CITY_GEO_TYPE, "month", "counts", False), [])
                  if fact.geo == city.geo)


def _periods(months):
    """The periods a monthly figure is offered for, added up on the server: the latest 12 months,
    then each calendar year, newest first -> [(key, label, option, [month, ...])]. The keys are the
    ones the page uses for a layer it adds up itself (static/js/municipal.js)."""
    if not months:
        return []

    def span(some):
        return _month_name(some[0]) if len(some) == 1 else f"{_month_name(some[0])} to {_month_name(some[-1])}"
    latest = months[-12:]
    periods = [("last12", span(latest), f"Latest {len(latest)} months", latest)]
    by_year = defaultdict(list)
    for month in months:
        by_year[month[:4]].append(month)
    for year in sorted(by_year, reverse=True):
        some = by_year[year]
        if len(some) == 12:
            periods.append((year, year, year, some))
        else:
            periods.append((year, span(some), f"{year} so far" if year == months[-1][:4] else f"{year}, in part", some))
    return periods


def _layer_block(city, layer, facts, hood_months):
    """A map layer for the page, or None when it has no facts yet. A layer the page adds up itself
    leaves its months in `hood_months`."""
    block = {"key": layer.key, "label": layer.label, "short": layer.short, "src": layer.src, "note": layer.note,
             "domain": layer.domain, "period": None, "values": {}}
    bases = [{"key": b.key, "label": b.label, "unit": b.unit} for b in layer.bases]
    if layer.timed:
        monthly = facts.get((layer.source, layer.metric, city.hood_geo_type, "month", "counts", False), [])
        if not monthly:
            return None
        by_month = defaultdict(dict)
        for fact in monthly:
            by_month[fact.period][city.hood_id(fact.geo)] = fact.value
        block.update(timed=True, bases=bases)
        if not layer.floor:
            hood_months[layer.key] = {month: sorted([hood, value] for hood, value in cells.items())
                                      for month, cells in sorted(by_month.items())}
            # Every month the layer covers, for the page to cut its periods from: a month in which
            # no neighbourhood had any is still a month ("latest 12 months" must not skip it).
            first, last = min(by_month), max(by_month)
            block["months"] = _months(city, layer, facts) or _month_keys(
                (int(first[:4]), int(first[5:7])), (int(last[:4]), int(last[5:7])))
            return block
        # Added up here, so a count under the floor never leaves the server. A neighbourhood that
        # is not listed for a period had none.
        block.update(floor=layer.floor, periods=[])
        for key, label, option, months in _periods(_months(city, layer, facts)):
            totals = defaultdict(int)
            for month in months:
                for hood, value in by_month.get(month, {}).items():
                    totals[hood] += value
            block["periods"].append({"key": key, "label": label, "option": option, "values": {
                str(hood): [total if total >= layer.floor else None] for hood, total in sorted(totals.items())}})
        return block
    by_basis = [facts.get((layer.source, layer.metric, city.hood_geo_type, "window", basis.data_type, False), [])
                for basis in layer.bases]
    windows = {fact.period for some in by_basis for fact in some}
    if not windows:
        return None
    # Only the newest window is drawn; any earlier one stays stored and is not sent. Newest = the
    # one that ENDS last: as text, "2025-11/2026-10" sorts after the newer "2025-10/2026-11".
    window = max(windows, key=lambda key: tuple(reversed(key.split("/"))))
    label, years = _window_label(window)
    block["period"] = layer.period or label
    block["bases"] = [{"key": b.key, "label": b.label, "unit": b.unit.format(years=years)} for b in layer.bases]
    values = defaultdict(lambda: [None] * len(layer.bases))
    for index, some in enumerate(by_basis):
        for fact in some:
            if fact.period == window:
                values[fact.geo][index] = fact.value
    block["values"] = dict(values)
    return block


def _breakdown_block(city, spec, facts):
    """A measure by age group (rows) and gender (columns) for each period on offer. A patient whose
    age or gender was not recorded is counted in `unknown`, outside the chart."""
    row_of = {band: index for index, (_, bands) in enumerate(city.age_groups) for band in bands}
    column_of = {gender: index for index, gender in enumerate(city.genders)}
    by_month = defaultdict(list)
    for fact in facts.get((spec.source, spec.metric, CITY_GEO_TYPE, "month", "counts", True), []):
        if fact.geo == city.geo:
            by_month[fact.period].append(fact)
    periods = []
    for key, label, option, months in _periods(_months(city, spec, facts)):
        cells, unknown = [[0] * len(city.genders) for _ in city.age_groups], 0
        for month in months:
            for fact in by_month.get(month, []):
                row, column = row_of.get(fact.dim), column_of.get(fact.dim2)
                if row is None or column is None:
                    unknown += fact.value
                else:
                    cells[row][column] += fact.value
        periods.append({"key": key, "label": label, "option": option, "cells": cells, "unknown": unknown})
    if not periods:
        return None
    return {"key": spec.key, "label": spec.label, "unit": spec.unit, "src": spec.src,
            "rows": [label for label, _ in city.age_groups], "cols": list(city.genders), "periods": periods}


def _iso(text, fmt="%B %d, %Y"):
    try:
        return datetime.datetime.strptime(text or "", fmt).date().isoformat()
    except ValueError:
        return None


def _month_keys(first, last):
    """Every "YYYY-MM" from `first` to `last` (both (year, month)), in order."""
    keys, (year, month) = [], first
    while (year, month) <= last:
        keys.append(f"{year}-{month:02d}")
        year, month = (year, month + 1) if month < 12 else (year + 1, 1)
    return keys


def das_block(city):
    """The seized-drug part: exhibits submitted from the city to Health Canada's Drug Analysis
    Service by the month received, and what was identified most often over the last
    DAS_WINDOW_MONTHS complete months. A month still filling in (the DAS Explorer's own rule,
    das_explorer.partial_keys) is left out instead of being drawn as a drop. None when the city
    has no exhibits."""
    from data_viz.das_explorer import DATASETS, partial_keys
    from data_viz.das_ingest import DAS_SOURCE_NAME
    name, province = city.das_city
    here = (DasSamples.city == name, DasSamples.province == province, DasSamples.date_received.isnot(None))
    month = func.to_char(DasSamples.date_received, "YYYY-MM")
    counts = dict(db.session.query(month, func.count()).filter(*here).group_by(month).all())
    newest = db.session.query(func.max(DasSamples.date_returned)).scalar()
    if not counts or newest is None:
        return None
    first = min(counts)
    keys = _month_keys((int(first[:4]), int(first[5:7])), (newest.year, newest.month))
    filling = set(partial_keys(DATASETS["id_all"]["pivot_dims"]["month_received"], keys))
    complete = [key for key in keys if key not in filling]
    if not complete:
        return None
    window = complete[-DAS_WINDOW_MONTHS:]
    start = datetime.date(int(window[0][:4]), int(window[0][5:7]), 1)
    year, last_month = int(window[-1][:4]), int(window[-1][5:7])
    end = datetime.date(year, last_month, calendar.monthrange(year, last_month)[1])
    in_window = here + (DasSamples.date_received >= start, DasSamples.date_received <= end)
    drug = func.coalesce(DasDrugCodes.display_name, DasSampleDrugs.drug_code)
    exhibits = func.count(func.distinct(DasSamples.sample_number))
    top = (db.session.query(drug, exhibits)
           .select_from(DasSamples)
           .join(DasSampleDrugs, DasSampleDrugs.sample_number == DasSamples.sample_number)
           .outerjoin(DasDrugCodes, DasDrugCodes.code == DasSampleDrugs.drug_code)
           .filter(*in_window).group_by(drug).order_by(exhibits.desc(), drug).limit(DAS_TOP_SUBSTANCES).all())
    source = DataSources.query.filter_by(name=DAS_SOURCE_NAME).first()
    return {"monthly": [[key, counts.get(key, 0)] for key in complete],
            "window": [start.isoformat(), end.isoformat()],
            "samples": sum(counts.get(key, 0) for key in window),
            "top": [[_DAS_NAMES.get(label, label), count] for label, count in top],
            "checked": _iso(source.last_updated_str) if source else None}


def _page(city, with_das):
    """The city's description for the page, as written in municipal_cities.py: its measures and
    tabs, without the seized-drug parts for a reader who does not get that data."""
    def kept(key):
        return with_das or key != "das"
    return {
        "measures": {m.key: {"name": m.name, "short": m.short or m.name, "unit": m.unit, "domain": m.domain,
                             "color": m.color, "series": m.series, "src": m.src, "sub": m.sub, "bars": m.bars,
                             "layer": m.layer}
                     for m in city.measures if kept(m.key)},
        "lead": [key for key in city.lead if kept(key)],
        "range_measure": city.range_measure,
        "tabs": [{"key": tab.key, "label": tab.label, "domain": tab.domain, "ranged": tab.ranged, "layer": tab.layer,
                  "sections": [{"heading": section.heading, "sub": section.sub, "dot": section.dot,
                                "items": list(section.items)}
                               for section in tab.sections if section.das is None or section.das == with_das]}
                 for tab in city.tabs],
        "about": [dict(zip(("label", "measure") if len(entry) == 2 else ("label", "src", "layer"), entry))
                  for entry in city.about if kept(entry[1])],
        "summary": city.summary,
        "overview_note": list(city.overview_note),
        "credits": city.credits[1 if with_das else 0],
        "disclaimer": city.disclaimer,
    }


def build_report(city, user):
    """The page's payload: the city's description (_page) and the figures it names. `ready` is
    False, with the registered sources still missing in `waiting`, until every series and layer
    has a published version: the page is one design and is not drawn with holes in it."""
    from data_scraping import registry
    from data_viz.das_explorer import das_access_allowed
    facts, withheld = _city_facts(city, user)
    series = {key: _series_points(city, spec, facts) for key, spec in city.series.items()}
    row = Visuals.query.filter_by(province=city.slug, name=city.report).first()
    files = ((row.visual_options or {}).get("files") or {}) if row else {}
    hood_months = {}
    layers = [block for block in (_layer_block(city, layer, facts, hood_months) for layer in city.layers) if block]
    breakdowns = [block for block in (_breakdown_block(city, spec, facts) for spec in city.breakdowns) if block]
    waiting = sorted({registry.SOURCES[key].label for key in city.files if key not in files})
    # What the description names and the facts do not hold.
    empty = ([f"series {key}" for key, points in series.items() if not points]
             + [f"layer {layer.key}" for layer in city.layers if layer.key not in {block["key"] for block in layers}]
             + [f"breakdown {spec.key}" for spec in city.breakdowns
                if spec.key not in {block["key"] for block in breakdowns}])
    if waiting or empty:
        if empty and not waiting and not withheld:
            # Every file is in and nothing is withheld from this viewer, so the page has no reason
            # to give: say here which part has no facts (a metric the cleaner stopped writing).
            logger.warning("The %s municipal report is not ready although every file is published: no facts for %s",
                           city.slug, ", ".join(empty))
        return {"city": city.slug, "name": city.name, "ready": False, "waiting": waiting}

    das = das_block(city) if das_access_allowed(user) else None
    payload = {"city": city.slug, "name": city.name, "ready": True, "series": series, "layers": layers,
               "hood_months": hood_months, "breakdowns": breakdowns, "das": None, **_page(city, das is not None)}
    checked = {key: files[key]["scraped"] for key in city.files}
    if das:
        series["das_monthly"] = das.pop("monthly")
        checked["das"] = das.pop("checked")
        payload["das"] = das
    payload["sources"] = {key: {"who": source.who, "what": source.what, "via": source.via, "url": source.url,
                                "cadence": source.cadence, "checked": checked[source.file]}
                          for key, source in city.sources.items() if source.file in checked}
    return payload
