# Ottawa Public Health: weekly suspected drug overdose ED visits and deaths (Open Ottawa).
#
# Both are ArcGIS hosted tables, one row per week ("Week starting on Monday" + a count). They are
# written as ONE tidy CSV -- week_start, measure, count -- so the pipeline's column-keyed contract
# (row-drop + settled-revision checks) applies and a gap is simply an absent row.
#
# Change check: each run reads the two layers' metadata (two small requests) and pulls rows only when
# a table's data was edited after the version we already hold. `scraped_on` is therefore the SOURCE's
# last-edit date (UTC), the same convention as Health Infobase's zip date. Known limit: a second edit
# on the same day as a manual Run now is not seen until the next weekly edit; the whole table is
# re-pulled each time, so it corrects itself within a week.
#
# Gaps: the deaths table has weeks with no row (2025-03-10, 2025-03-24) and never contains a 0, so a
# missing week is probably a zero-death week the source's aggregation dropped -- unconfirmed with
# OPH. Missing weeks are kept absent (never written as 0) and logged, not treated as an error.
#
# No Selenium: plain HTTP via scraping_utilities.arcgis, so this module imports on the web image.

# Python Standard Library Imports
import csv
import datetime
import os

# Internal Dependency Imports
from data_scraping.context import ScrapeResult
from data_scraping.scraping_utilities import arcgis

KEY = "onOttawaPublicHealth"
_SERVICES = "https://services.arcgis.com/G6F8XLCl5KtAlZ2G/arcgis/rest/services"
WEEK_FIELD = "Week_starting_on_Monday"
# (measure written to the file, layer, the layer's count field)
MEASURES = (
    ("ed_visits", f"{_SERVICES}/Suspected_Drug_Overdose_Emergency_Department_Visits_in_Ottawa/FeatureServer/0",
     "Number_of_suspected_drug_overdose_ED_visits_in_Ottawa_hospitals"),
    ("deaths", f"{_SERVICES}/Suspected_Drug_Overdose_Deaths_in_Ottawa/FeatureServer/0",
     "Number_of_suspected_drug_overdose_deaths_in_Ottawa"),
)
COLUMNS = ("week_start", "measure", "count")
_WEEK = datetime.timedelta(days=7)
_MAX_LISTED = 10


def _parse_week(value):
    if not isinstance(value, str) or len(value.strip()) != 10:
        return None
    try:
        return datetime.date.fromisoformat(value.strip())
    except ValueError:
        return None


def _is_count(value):
    if isinstance(value, bool):
        return False
    if isinstance(value, float):
        return value.is_integer() and value >= 0
    return isinstance(value, int) and value >= 0


def tidy(measure, features, value_field):
    """One table's rows as ([(week_start, measure, count)], [problem strings]). A week that is not a
    YYYY-MM-DD Monday, a repeated week, or a count that is not a non-negative whole number is a
    problem -- the caller refuses to write a file when there is any."""
    if not features:
        return [], [f"{measure}: the table returned no rows"]
    missing = [field for field in (WEEK_FIELD, value_field) if field not in features[0]]
    if missing:
        return [], [f"{measure}: field(s) {', '.join(missing)} missing (the table has: "
                    f"{', '.join(sorted(features[0]))})"]
    rows, problems, seen = [], [], set()
    for attrs in features:
        week = _parse_week(attrs.get(WEEK_FIELD))
        if week is None:
            problems.append(f"{measure}: week {attrs.get(WEEK_FIELD)!r} is not a YYYY-MM-DD date")
        elif week.weekday() != 0:
            problems.append(f"{measure}: {week} is not a Monday")
        elif week in seen:
            problems.append(f"{measure}: week {week} appears more than once")
        elif not _is_count(attrs.get(value_field)):
            problems.append(f"{measure}: week {week} has count {attrs.get(value_field)!r}")
        else:
            seen.add(week)
            rows.append((week, measure, int(attrs[value_field])))
    return rows, problems


def missing_weeks(rows):
    """{measure: [week_start, ...]} for weeks absent between a measure's first and last week."""
    by_measure = {}
    for week, measure, _ in rows:
        by_measure.setdefault(measure, set()).add(week)
    gaps = {}
    for measure, weeks in by_measure.items():
        cursor, last, absent = min(weeks), max(weeks), []
        while cursor <= last:
            if cursor not in weeks:
                absent.append(cursor)
            cursor += _WEEK
        if absent:
            gaps[measure] = absent
    return gaps


def write_csv(path, rows):
    """Sorted, fixed line endings: identical data always produces an identical file (and hash)."""
    with open(path, "w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle, lineterminator="\n")
        writer.writerow(COLUMNS)
        for week, measure, count in sorted(rows, key=lambda row: (row[1], row[0])):
            writer.writerow((week.isoformat(), measure, count))


def scrape(ctx):
    edited_on = max(arcgis.last_edit_date(arcgis.layer_info(layer)) for _, layer, _ in MEASURES)
    if ctx.active and ctx.active.scraped_on and edited_on <= ctx.active.scraped_on:
        return ScrapeResult.no_new_data(
            f"OPH tables last edited {edited_on}, active version {ctx.active.scraped_on}")

    rows, problems = [], []
    for measure, layer, value_field in MEASURES:
        measure_rows, measure_problems = tidy(measure, arcgis.query_all(layer, WEEK_FIELD), value_field)
        rows.extend(measure_rows)
        problems.extend(measure_problems)
    if problems:
        more = f" (+{len(problems) - _MAX_LISTED} more)" if len(problems) > _MAX_LISTED else ""
        raise ValueError("Ottawa Public Health: " + "; ".join(problems[:_MAX_LISTED]) + more)

    for measure, weeks in sorted(missing_weeks(rows).items()):
        ctx.log.warning("%s: %s has no row for week(s) %s -- kept as gaps, not zeros",
                        KEY, measure, ", ".join(week.isoformat() for week in weeks))

    # Data runs "until" the first day after the newest week any measure reports.
    data_until = max(week for week, _, _ in rows) + _WEEK
    path = os.path.join(ctx.work_dir, f"{edited_on:%Y%m%d}_{data_until:%Y%m%d}_{KEY}.csv")
    write_csv(path, rows)
    return ScrapeResult.new_data(path, data_until, edited_on)


# Manual run: python -m data_scraping.sources.onOttawaPublicHealth  (writes into ./output)
if __name__ == "__main__":
    from data_scraping.context import ScrapeContext
    ctx = ScrapeContext(os.path.join(os.getcwd(), "output"), None, None)
    try:
        print(scrape(ctx))
    finally:
        ctx.close()
