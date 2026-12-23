###########################################################################################
#                 Municipal report cleaners: scraped city files -> DataPoints               #
# One cleaner per city, registered in generate_visuals.V1_DIRECT under the city's scope key #
# ("ottawa", "winnipeg"). A city report is ONE Visuals row with no metric of its own (see   #
# app_config/visuals/onOttawa.json): the row carries who may open the report, and the page  #
# (data_viz/municipal.py) selects its facts by metric. So a cleaner here writes through     #
# VisualWriter.measure(), naming the metric and geo type of every fact.                     #
#                                                                                           #
# The facts are ordinary star-schema rows: data_metric is the event, and geo_type is one of  #
# - "city" (geo "Ottawa" or "Winnipeg");                                                    #
# - the city's neighbourhood type: "ons_neighbourhood" for Ottawa (geo = the Ottawa         #
#   Neighbourhood Study id, which is what every table and the boundary file share; names    #
#   drift between tables) or "winnipeg_neighbourhood" (geo = hood_slug(name), because the   #
#   source's own ids repeat);                                                               #
# - "health_region" or "province", for a series shown beside the city's for context         #
#   (Manitoba Health's figures for the Winnipeg health region and for Manitoba).            #
# The period is a week ("2026-11-16", the Monday), a month, a quarter, or a window          #
# ("2021/2025") for the neighbourhood tables the source publishes as one figure for several #
# years. A fact may also carry an age group and a gender as its two dimensions (Winnipeg's  #
# patients); such a fact is a split of a city figure and is never added into it.            #
###########################################################################################

import calendar
import datetime
import json
import os

import pandas

from data_viz.generate_visuals import SUPPRESSED, output_dir
from data_viz.municipal_spec import (
    AGE_DIMENSION, CITY_GEO_TYPE, GENDER_DIMENSION, HEALTH_REGION_GEO_TYPE, KILOGRAMS, MANITOBA,
    MANITOBA_HEALTH_SOURCE, NEIGHBOURHOOD_GEO_TYPE, OPH_SOURCE, OTTAWA, OTTAWA_REPORT, PARAMEDIC_SOURCE,
    PROVINCE_GEO_TYPE, WFPS_NALOXONE_METRIC, WFPS_SOURCE, WFPS_SUBSTANCE_METRICS, WINNIPEG,
    WINNIPEG_NEIGHBOURHOOD_GEO_TYPE, WINNIPEG_REPORT, hood_slug)

_OPH_ABOUT = (
    "Ottawa Public Health and the City of Ottawa publish these figures on Open Ottawa: weekly "
    "emergency department visits and deaths from suspected drug overdoses, confirmed opioid "
    "overdose visits and deaths (city-wide and by neighbourhood), and needles and glass pipes "
    "recovered from public places.")
_PARAMEDIC_ABOUT = (
    "These are the Ottawa Paramedic Service's calls for suspected overdose, taken from Ottawa "
    "Public Health's Overdose Overview Dashboard. The dashboard shows about a year at a time, so "
    "we keep older weeks and months from earlier readings.")
_OPH_LINK = "https://open.ottawa.ca/"
_PARAMEDIC_LINK = ("https://www.ottawapublichealth.ca/statistics-and-reports/substance-use-health-and-overdose/"
                   "ottawas-overdose-overview-dashboard/")


class SourceFile:
    """The newest file of one registered source in the output directory, with the two dates its
    name carries (`<scraped>_<data until>_<key>.<ext>`)."""

    def __init__(self, key, path):
        self.key = key
        self.path = path
        scraped, until = os.path.basename(path).split("_")[:2]
        self.scraped = datetime.datetime.strptime(scraped, "%Y%m%d").date()
        self.until = datetime.datetime.strptime(until, "%Y%m%d").date()

    @classmethod
    def newest(cls, key):
        """The source's newest file, or None when the output directory has none."""
        folder = output_dir()
        names = sorted(name for name in os.listdir(folder)
                       if f"_{key}." in name and not name.endswith("Zone.Identifier"))
        return cls(key, os.path.join(folder, names[-1])) if names else None

    def csv(self):
        # Everything as text: a week is a key, not a timestamp, and pandas would read "N/A" as missing.
        return pandas.read_csv(self.path, dtype=str, keep_default_na=False)

    def sheets(self):
        return pandas.read_excel(self.path, engine="calamine", sheet_name=None)

    def dates(self):
        return {"scraped": self.scraped.isoformat(), "until": self.until.isoformat()}


def _long_date(day):
    return day.strftime("%B %d, %Y")


def _source(name, about, link, files):
    """The DataSources block for facts read from `files`: last updated = the newest pull, data
    until = the furthest any of them reaches."""
    return {"name": name, "about": about, "link": link,
            "last_updated": _long_date(max(f.scraped for f in files)),
            "data_until": _long_date(max(f.until for f in files))}


def _number(value):
    """A cell as a number, or None when it is blank."""
    if value is None or pandas.isna(value) or (isinstance(value, str) and not value.strip()):
        return None
    number = float(value)
    return int(number) if number.is_integer() else number


def _rows(frame):
    return frame.to_dict("records")


def _window(first, last):
    return f"{first}/{last}"


def _neighbourhood_window(v, metric, rows, window, count_column):
    """One multi-year (or rolling) figure per neighbourhood. A blank count is one the source holds
    back because it is small: written as suppressed, with its rate. A blank rate beside a real
    count is simply not published (no resident count for that area): no fact."""
    for row in rows:
        geo = str(int(row["neighbourhood_id"]))
        count, rate = _number(row[count_column]), _number(row["rate_per_100k"])
        held_back = count is None
        v.measure(metric, NEIGHBOURHOOD_GEO_TYPE, geo, window, SUPPRESSED if held_back else count,
                  time_frame_type="window")
        if rate is not None or held_back:
            v.measure(metric, NEIGHBOURHOOD_GEO_TYPE, geo, window, SUPPRESSED if held_back else rate,
                      time_frame_type="window", data_type="rates")


def _one_window(rows, describe):
    """The single window a neighbourhood table covers. Two would mean the source started
    publishing a series, which this cleaner does not read as one."""
    windows = {describe(row) for row in rows}
    if len(windows) != 1:
        raise ValueError(f"expected one period in a neighbourhood table, found {sorted(windows)}")
    return windows.pop()


def _by_window(rows):
    """{(first, last): rows} of a table that holds one window per pull. The paramedic scraper keeps
    every rolling window the dashboard has shown, so its table grows by a window each time the
    dashboard moves on."""
    windows = {}
    for row in rows:
        windows.setdefault((row["period_start"], row["period_end"]), []).append(row)
    return windows


def _report_writer(writer, target, report):
    """The writer for a city's one report row. Without the row there is nowhere to write, and
    returning quietly would let a publish finish as "Published" with nothing on the page: so this
    raises, and the publish fails with the reason."""
    v = writer.visual(target, report)
    if v is None:
        raise LookupError(f"There is no Visuals row for {target}/{report}, so none of its figures can be "
                          "written. Run `flask define-visuals`, then publish or rebuild again.")
    return v


OTTAWA_SOURCES = ("onOttawaPublicHealth", "onOttawaOpenData", "onOttawaParamedic")


def v1_ottawa_export_clean(writer, target):
    """Ottawa's municipal report: Ottawa Public Health's weekly suspected-overdose counts, the Open
    Ottawa tables and the paramedic calls read from the OPH dashboard. Police calls are collected
    but not read here (not shown until their framing is settled).

    The three files feed separate figures, so this writes whichever of them are present
    (generate_visuals.SEPARABLE_TARGETS): the first of them can be published before the others
    have a version. The page itself waits until all three are in (municipal.build_report)."""
    weekly, open_data, paramedic = (SourceFile.newest(key) for key in OTTAWA_SOURCES)
    present = [f for f in (weekly, open_data, paramedic) if f is not None]
    if not present:
        raise FileNotFoundError(f"None of {', '.join(OTTAWA_SOURCES)} found in the output directory!")
    v = _report_writer(writer, target, OTTAWA_REPORT)

    if weekly or open_data:
        v.use_source(_source(OPH_SOURCE, _OPH_ABOUT, _OPH_LINK, [f for f in (weekly, open_data) if f]))
    if weekly:
        _ottawa_weekly(v, weekly)
    if open_data:
        _ottawa_open_data(v, open_data)
    if paramedic:
        v.use_source(_source(PARAMEDIC_SOURCE, _PARAMEDIC_ABOUT, _PARAMEDIC_LINK, [paramedic]))
        _ottawa_paramedic(v, paramedic)

    # When each file was last pulled and how far it reaches: the page shows both beside every figure.
    v.options({"files": {f.key: f.dates() for f in present}})


def _ottawa_weekly(v, weekly):
    """Ottawa Public Health: weekly suspected overdoses. A week the source leaves out stays out."""
    metrics = {"ed_visits": "suspected_overdose_ed_visits", "deaths": "suspected_overdose_deaths"}
    for row in _rows(weekly.csv()):
        v.measure(metrics[row["measure"]], CITY_GEO_TYPE, OTTAWA, row["week_start"],
                  int(row["count"]), time_frame_type="week")


def _ottawa_open_data(v, open_data):
    tables = open_data.sheets()
    # ----- confirmed counts for the city -----
    for row in _rows(tables["confirmed_opioid_ed_visits"]):
        v.measure("confirmed_opioid_ed_visits", CITY_GEO_TYPE, OTTAWA, row["month"], _number(row["visits"]),
                  time_frame_type="month")
    for row in _rows(tables["confirmed_opioid_deaths"]):
        v.measure("confirmed_opioid_deaths", CITY_GEO_TYPE, OTTAWA, row["quarter"], _number(row["deaths"]),
                  time_frame_type="quarter")

    # ----- confirmed counts by neighbourhood, one figure for several years -----
    for sheet, metric, column in (("ed_visits_by_neighbourhood", "confirmed_overdose_ed_visits", "visits"),
                                  ("opioid_deaths_by_neighbourhood", "confirmed_opioid_deaths", "deaths")):
        rows = _rows(tables[sheet])
        first, last = _one_window(rows, lambda row: row["years"]).split("-")
        _neighbourhood_window(v, metric, rows, _window(first, last), column)

    # ----- needles and glass pipes recovered (each row is one pick-up place and month) -----
    needles = tables["recovered_needles"]
    by_month = needles.groupby("month")[["needles", "glass_pipes"]].sum()
    for month, totals in by_month.iterrows():
        v.measure("needles_recovered", CITY_GEO_TYPE, OTTAWA, month, _number(totals["needles"]),
                  time_frame_type="month")
        v.measure("glass_pipes_recovered", CITY_GEO_TYPE, OTTAWA, month, _number(totals["glass_pipes"]),
                  time_frame_type="month")
    located = needles.dropna(subset=["neighbourhood_id"])
    by_place = located.groupby(["month", "neighbourhood_id"])["needles"].sum()
    for (month, neighbourhood), total in by_place.items():
        if total:   # a neighbourhood with none recorded in a month is a zero the page fills in
            v.measure("needles_recovered", NEIGHBOURHOOD_GEO_TYPE, str(int(neighbourhood)), month,
                      _number(total), time_frame_type="month")
    boxes = tables["needle_drop_boxes"].dropna(subset=["weight_kg"])
    for month, weight in boxes.groupby("month")["weight_kg"].sum().items():
        v.measure("needle_drop_box_weight", CITY_GEO_TYPE, OTTAWA, month, round(float(weight), 2),
                  time_frame_type="month", data_type=KILOGRAMS)


def _ottawa_paramedic(v, paramedic):
    """Ottawa Paramedic Service: calls for suspected overdose, by week, by month and by
    neighbourhood. Every rolling window the file holds is stored, each under the months the
    dashboard gave it; the report draws the newest (`municipal._layer_block`) and the earlier ones
    are kept for later use."""
    calls = paramedic.sheets()
    for row in _rows(calls["weekly"]):
        v.measure("paramedic_overdose_calls", CITY_GEO_TYPE, OTTAWA, str(row["week_start"])[:10],
                  _number(row["calls"]), time_frame_type="week")
    for row in _rows(calls["monthly"]):
        v.measure("paramedic_overdose_calls", CITY_GEO_TYPE, OTTAWA, row["month"], _number(row["calls"]),
                  time_frame_type="month")
    for (first, last), rows in sorted(_by_window(_rows(calls["neighbourhoods"])).items()):
        _neighbourhood_window(v, "paramedic_overdose_calls", rows, _window(first, last), "calls")


# --------------------------------------------------------------------------------------- #
# Winnipeg
# --------------------------------------------------------------------------------------- #

_WFPS_ABOUT = (
    "The Winnipeg Fire Paramedic Service publishes two tables on the City of Winnipeg's open data "
    "site: the substances its paramedic crews record for each patient, and the patients they give "
    "naloxone. We keep every row from 2023 and count patients, so a patient with two substances "
    "is counted once under each.")
_WFPS_LINK = "https://data.winnipeg.ca/browse?category=Fire+and+Paramedic+Service"
_MANITOBA_ABOUT = (
    "Manitoba Health's Substance-related Harms Surveillance Report is updated each quarter. We "
    "read the numbers behind its charts: take-home naloxone kits sent to each health region, and "
    "deaths and emergency department visits for Manitoba as a whole.")
_MANITOBA_LINK = "https://manitoba.ca/mh/srh-public-report.html"
_UNKNOWN = "Unknown"
_GEO_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static", "assets", "municipal_geo.json")
# figure, series in the Manitoba report -> (metric, geo type, geo)
_MANITOBA_FIGURES = {
    ("take_home_naloxone_kits", "Winnipeg"): ("take_home_naloxone_kits", HEALTH_REGION_GEO_TYPE, WINNIPEG),
    ("deaths", "Confirmed Fatalities"): ("substance_related_deaths", PROVINCE_GEO_TYPE, MANITOBA),
    ("overdose_ed_visits", "Total"): ("overdose_ed_visits", PROVINCE_GEO_TYPE, MANITOBA),
}

WINNIPEG_SOURCES = ("mbWinnipegOpenData", "mbHarmsReport")


def v1_winnipeg_export_clean(writer, target):
    """Winnipeg's municipal report: the Fire Paramedic Service's patient tables and Manitoba
    Health's quarterly report. Like Ottawa's, the files feed separate figures, so this writes
    whichever are present and the page waits for both."""
    paramedic, report = (SourceFile.newest(key) for key in WINNIPEG_SOURCES)
    present = [f for f in (paramedic, report) if f is not None]
    if not present:
        raise FileNotFoundError(f"None of {', '.join(WINNIPEG_SOURCES)} found in the output directory!")
    v = _report_writer(writer, target, WINNIPEG_REPORT)
    if paramedic:
        v.use_source(_source(WFPS_SOURCE, _WFPS_ABOUT, _WFPS_LINK, [paramedic]))
        _winnipeg_paramedic(v, paramedic)
    if report:
        v.use_source(_source(MANITOBA_HEALTH_SOURCE, _MANITOBA_ABOUT, _MANITOBA_LINK, [report]))
        _winnipeg_report(v, report)
    v.options({"files": {f.key: f.dates() for f in present}})


def _patients(rows):
    """One row per patient: an incident and patient number name a patient once, whatever the
    number of rows (the incident number alone is not unique across years, hence the date)."""
    return rows.drop_duplicates(["incident_number", "patient_number", "dispatch_date"])


def _complete_weeks(first_day, until):
    """The Mondays of every week that lies wholly inside first_day..until."""
    monday = first_day + datetime.timedelta(days=(7 - first_day.weekday()) % 7)
    weeks = []
    while monday + datetime.timedelta(days=6) <= until:
        weeks.append(monday.isoformat())
        monday += datetime.timedelta(days=7)
    return weeks


def _complete_months(first_day, until):
    """"YYYY-MM" for every month that lies wholly inside first_day..until."""
    year, month = (first_day.year, first_day.month) if first_day.day == 1 else (
        first_day.year + first_day.month // 12, first_day.month % 12 + 1)
    months = []
    while datetime.date(year, month, calendar.monthrange(year, month)[1]) <= until:
        months.append(f"{year}-{month:02d}")
        year, month = (year, month + 1) if month < 12 else (year + 1, 1)
    return months


def _winnipeg_hood_ids():
    """The neighbourhood ids the map can draw for Winnipeg."""
    with open(_GEO_FILE, encoding="utf-8") as handle:
        return {hood["id"] for hood in json.load(handle)["hoods"].get("winnipeg", [])}


def _newest_day(rows, table):
    """The newest dispatch date in one of the two tables: its weeks and months are whole up to
    that day and no further."""
    if rows.empty:
        raise ValueError(f"the Winnipeg file's {table} table has no rows")
    return pandas.to_datetime(rows["dispatch_date"]).max().date()


def _winnipeg_paramedic(v, paramedic):
    """Patients by week and month for the city, by month and neighbourhood, and by month, age group
    and gender. Only whole weeks and months are written, and a week or month with no patient is a
    zero, not a gap.

    The two tables are separate datasets on the portal, so each is whole up to ITS OWN newest
    dispatch date (the file's "data until" is the later of the two): a table that stopped a few
    days before the other must not have those days written as a week with fewer patients. And a
    zero is only written for a substance the table still lists: one with no row at all has been
    renamed or dropped by the source, and writing zeros for its whole history would publish that
    as a fall to nothing."""
    from data_scraping.sources.mbWinnipegOpenData import START
    tables = paramedic.sheets()
    substances, naloxone = tables["substance_use"], tables["naloxone"]
    listed = set(substances["substance"].dropna())
    gone = [word for word in WFPS_SUBSTANCE_METRICS if word not in listed]
    if gone:
        raise ValueError(f"the Winnipeg substance table has no rows for {', '.join(gone)} (it lists: "
                         f"{', '.join(sorted(map(str, listed)))}). If the source has renamed a substance, "
                         "update WFPS_SUBSTANCE_METRICS.")
    substances_end, naloxone_end = _newest_day(substances, "substance_use"), _newest_day(naloxone, "naloxone")
    counted = {metric: (_patients(substances[substances["substance"] == word]), substances_end)
               for word, metric in WFPS_SUBSTANCE_METRICS.items()}
    counted[WFPS_NALOXONE_METRIC] = (_patients(naloxone), naloxone_end)
    on_the_map, unmapped = _winnipeg_hood_ids(), set()
    ages, genders = set(), set()
    for metric, (patients, until) in counted.items():
        weeks, months = _complete_weeks(START, until), _complete_months(START, until)
        day = pandas.to_datetime(patients["dispatch_date"])
        patients = patients.assign(
            week=(day - pandas.to_timedelta(day.dt.weekday, unit="D")).dt.strftime("%Y-%m-%d"),
            month=patients["dispatch_date"].astype(str).str[:7],
            age=patients["age"].fillna(_UNKNOWN), gender=patients["gender"].fillna(_UNKNOWN))
        by_week, by_month = patients.groupby("week").size(), patients.groupby("month").size()
        for week in weeks:
            v.measure(metric, CITY_GEO_TYPE, WINNIPEG, week, int(by_week.get(week, 0)), time_frame_type="week")
        for month in months:
            v.measure(metric, CITY_GEO_TYPE, WINNIPEG, month, int(by_month.get(month, 0)), time_frame_type="month")
        whole = patients[patients["month"].isin(months)]
        ages |= set(whole["age"])
        genders |= set(whole["gender"])
        for (month, age, gender), count in whole.groupby(["month", "age", "gender"]).size().items():
            v.measure(metric, CITY_GEO_TYPE, WINNIPEG, month, int(count), time_frame_type="month",
                      dimension=(AGE_DIMENSION, age), dimension2=(GENDER_DIMENSION, gender))
        placed = whole.dropna(subset=["neighbourhood"])
        placed = placed.assign(hood=placed["neighbourhood"].map(hood_slug))
        unmapped |= set(placed.loc[~placed["hood"].isin(on_the_map), "neighbourhood"])
        for (month, hood), count in placed.groupby(["month", "hood"]).size().items():
            v.measure(metric, WINNIPEG_NEIGHBOURHOOD_GEO_TYPE, hood, month, int(count), time_frame_type="month")
    if unmapped:
        print(f"  ! Winnipeg neighbourhood(s) the map does not have: {', '.join(sorted(unmapped))}. Their "
              "patients are in the city's counts but not on the map (rebuild municipal_geo.json).")
    _report_uncharted(ages, genders)


def _report_uncharted(ages, genders):
    """Say which age bands and genders in the file the age and gender chart has no place for. The
    page counts their patients as "not recorded" (municipal._breakdown_block), which is right for
    the source's own "Unknown" and wrong for a band it has added or respelled."""
    from data_viz.municipal_cities import WINNIPEG_CITY
    charted_ages = {band for _, bands in WINNIPEG_CITY.age_groups for band in bands}
    new_ages = sorted(map(str, ages - charted_ages - {_UNKNOWN}))
    new_genders = sorted(map(str, genders - set(WINNIPEG_CITY.genders) - {_UNKNOWN}))
    if new_ages:
        print(f"  ! Winnipeg age group(s) the age and gender chart has no row for: {', '.join(new_ages)}. Their "
              "patients are shown as \"not recorded\" (add the band to the city's age_groups).")
    if new_genders:
        print(f"  ! Winnipeg gender(s) the age and gender chart has no column for: {', '.join(new_genders)}. Their "
              "patients are shown as \"not recorded\".")


def _winnipeg_report(v, report):
    """Manitoba Health's quarterly figures the page draws; the file's other charts are kept in the
    archive and not read."""
    found = set()
    for row in _rows(report.csv()):
        target = _MANITOBA_FIGURES.get((row["figure"], row["series"]))
        if target is None:
            continue
        metric, geo_type, geo = target
        found.add((row["figure"], row["series"]))
        v.measure(metric, geo_type, geo, row["quarter"], _number(row["value"]), time_frame_type="quarter")
    missing = sorted(set(_MANITOBA_FIGURES) - found)
    if missing:
        raise ValueError("the Manitoba report file has no " + ", ".join(f"{f} / {s}" for f, s in missing))
