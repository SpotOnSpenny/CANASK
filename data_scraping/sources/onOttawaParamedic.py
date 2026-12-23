# Ottawa Paramedic Service calls for suspected overdose, as shown on Ottawa Public Health's
# "Ottawa's Overdose Overview" dashboard (a public Power BI report). OPH does not publish these on
# Open Ottawa because the Paramedic Service owns them; OPH's guidance (email to the project, Nov
# 2026) is that the dashboard figures may be transcribed/scraped, cited, with a disclaimer.
#
# !! Scope: this reads ONLY what the dashboard's own charts display, by replaying each chart's stored
# query unchanged (scraping_utilities.powerbi). The report's dataset also holds a call-level table
# behind those charts; it is never queried here and must not be -- it is not published data. !!
#
# Three charts -> three sheets of one workbook:
#   weekly          week_start (Monday), calls            -- the chart shows a rolling ~52 weeks
#   monthly         month (YYYY-MM), calls                -- the chart shows May 2024 on
#   neighbourhoods  period_start, period_end, neighbourhood_id (ONS), neighbourhood_name, calls,
#                   rate_per_100k, pulled_on              -- one rolling 12-month window per pull
# A blank `calls` is a count the dashboard suppresses (under 5); a blank `rate_per_100k` is a rate it
# suppresses (small counts). The neighbourhood window is read from the chart's title -- the title
# and the chart's own date filter disagree by a month as of 2026-11, and the title is what readers see.
# The title has also named the same 12 months two ways ("November 2025 to October 2026", then
# "October 2025 to November 2026"), so every row carries `pulled_on`: the dashboard's refresh date
# on which the row's figures were first read as they stand. It is what tells two windows apart, and
# it moves only when a figure does (see pull_dated).
#
# History: all three charts are windows, so every scrape merges onto the live version
# (ctx.fetch_active): periods only the previous version has are kept, and the fresh value wins where
# both have one (recent weeks are revised). !! An Upload skips this merge -- never upload a raw
# workbook from a manual run; pass the live workbook to the manual run instead (see the bottom). !!
#
# Change check: opening the report is two requests; nothing is queried unless the dataset was
# refreshed (or the report edited) after the version we hold. `scraped_on` is that date (UTC).
#
# No Selenium: plain HTTP, so this module imports on the web image.

# Python Standard Library Imports
import datetime
import os
import re
import shutil
import sys

# Internal Dependency Imports
from data_scraping.context import ScrapeResult
from data_scraping.scraping_utilities import powerbi, workbook

KEY = "onOttawaParamedic"
# The report embedded on ottawapublichealth.ca/.../ottawas-overdose-overview-dashboard/ (English page).
EMBED_URL = ("https://app.powerbi.com/view?r=eyJrIjoiMWRiZTczMTEtMTIyMC00YTJiLWI2N2UtMWI3OWJhZjNkZGI4IiwidCI6"
             "ImRmY2MwMzNkLWRmODctNGM2ZS1hMWI4LThlYWE3M2YxYjcyZSJ9")
PAGE = "37a29daebc00d5c90940"

# The fields each chart shows; a chart is found by these, not by its internal id.
CALLS = "Paramedic Calls for Service - Sharepoint File.Paramedic Calls"
WEEK = "Calendar.Start of Week"
YEAR = "Calendar.Start of Month.Variation.Date Hierarchy.Year"
MONTH = "Calendar.Start of Month.Variation.Date Hierarchy.Month"
ONS_ID = "Paramedic calls for service mapping.ONS_ID"
ONS_NAME = "Min(Paramedic calls for service mapping.ONS_NameEN Formatted)"
ONS_CALLS = "Paramedic calls for service mapping.Number of paramedic calls suppr"
ONS_RATE = "Paramedic calls for service mapping.Rate per 100,000"
WEEKLY_CHART = {"Category": [WEEK], "Y": [CALLS]}
MONTHLY_CHART = {"Category": [YEAR, MONTH], "Y": [CALLS]}
NEIGHBOURHOOD_CHART = {"Category": [ONS_ID], "Value": [ONS_RATE]}   # the rate map; it carries the counts too

# sheet -> (columns, how many leading columns identify a row)
SHEETS = {
    "weekly": (("week_start", "calls"), 1),
    "monthly": (("month", "calls"), 1),
    "neighbourhoods": (("period_start", "period_end", "neighbourhood_id", "neighbourhood_name", "calls",
                        "rate_per_100k", "pulled_on"), 3),
}
_HOOD_KEY = SHEETS["neighbourhoods"][1]
_HOOD_FIGURES = len(SHEETS["neighbourhoods"][0]) - 1      # every column before `pulled_on`
_BEFORE_PULL_DATES = SHEETS["neighbourhoods"][0][:_HOOD_FIGURES]   # the sheet as written until 2026-12-21
_MONTHS = ("January", "February", "March", "April", "May", "June", "July", "August", "September", "October",
           "November", "December")
_WINDOW = re.compile(r"([A-Z][a-z]+) (\d{4}) to ([A-Z][a-z]+) (\d{4})")
_MAX_LISTED = 10


def _count(value):
    """A displayed count: a non-negative whole number, or None where the dashboard shows nothing."""
    value = powerbi.literal(value)
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value < 0 or float(value) != int(value):
        raise ValueError(f"{value!r} is not a count")
    return int(value)


def _rate(value):
    """A displayed rate, rounded to 6 decimals: the feed carries 17 significant digits, more than a
    spreadsheet cell keeps, and the merge re-reads these from the live workbook."""
    value = powerbi.literal(value)
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value < 0:
        raise ValueError(f"{value!r} is not a rate")
    return round(float(value), 6)


def _missing(rows, fields, what):
    if not rows:
        return [f"{what}: the chart returned no rows"]
    absent = [field for field in fields if field not in rows[0]]
    return [f"{what}: field(s) missing: {', '.join(absent)}"] if absent else []


def weekly_rows(rows):
    """([(week_start, calls)], problems) from the weekly chart."""
    problems = _missing(rows, (WEEK, CALLS), "weekly")
    if problems:
        return [], problems
    out, seen = [], set()
    for row in rows:
        stamp = row[WEEK]
        if isinstance(stamp, bool) or not isinstance(stamp, (int, float)):
            problems.append(f"weekly: week {stamp!r} is not a date")
            continue
        week = datetime.datetime.fromtimestamp(stamp / 1000, datetime.timezone.utc).date()
        try:
            calls = _count(row[CALLS])
        except ValueError as exc:
            problems.append(f"weekly: week {week}: {exc}")
            continue
        if week.weekday() != 0:
            problems.append(f"weekly: {week} is not a Monday")
        elif week in seen:
            problems.append(f"weekly: week {week} appears more than once")
        elif calls is None:
            problems.append(f"weekly: week {week} has no count")
        else:
            seen.add(week)
            out.append((week.isoformat(), calls))
    return out, problems


def monthly_rows(rows):
    """([(month "YYYY-MM", calls)], problems) from the monthly chart."""
    problems = _missing(rows, (YEAR, MONTH, CALLS), "monthly")
    if problems:
        return [], problems
    out, seen = [], set()
    for row in rows:
        year, name = row[YEAR], row[MONTH]
        if isinstance(year, bool) or not isinstance(year, int) or name not in _MONTHS:
            problems.append(f"monthly: {name!r} {year!r} is not a month")
            continue
        month = f"{year}-{_MONTHS.index(name) + 1:02d}"
        try:
            calls = _count(row[CALLS])
        except ValueError as exc:
            problems.append(f"monthly: {month}: {exc}")
            continue
        if month in seen:
            problems.append(f"monthly: {month} appears more than once")
        elif calls is None:
            problems.append(f"monthly: {month} has no count")
        else:
            seen.add(month)
            out.append((month, calls))
    return out, problems


def window_from_title(title):
    """("2025-11", "2026-10") from "... by ONS neighborhood, November 2025 to October 2026"."""
    match = _WINDOW.search(title or "")
    if not match or match.group(1) not in _MONTHS or match.group(3) not in _MONTHS:
        raise ValueError(f"neighbourhoods: no 'Month YYYY to Month YYYY' window in the chart title {title!r}")
    return (f"{match.group(2)}-{_MONTHS.index(match.group(1)) + 1:02d}",
            f"{match.group(4)}-{_MONTHS.index(match.group(3)) + 1:02d}")


def neighbourhood_rows(rows, window):
    """([(period_start, period_end, id, name, calls, rate)], problems, rows with no neighbourhood)."""
    problems = _missing(rows, (ONS_ID, ONS_NAME, ONS_CALLS, ONS_RATE), "neighbourhoods")
    if problems:
        return [], problems, 0
    out, seen, unplaced = [], set(), 0
    for row in rows:
        ons_id = row[ONS_ID]
        if ons_id is None:
            unplaced += 1     # the chart's "no neighbourhood" bucket; it is not drawn on the map
            continue
        name = row[ONS_NAME]
        if isinstance(ons_id, bool) or not isinstance(ons_id, int) or not isinstance(name, str) or not name.strip():
            problems.append(f"neighbourhoods: {ons_id!r} / {name!r} is not a neighbourhood")
            continue
        try:
            calls, rate = _count(row[ONS_CALLS]), _rate(row[ONS_RATE])
        except ValueError as exc:
            problems.append(f"neighbourhoods: {name.strip()}: {exc}")
            continue
        if ons_id in seen:
            problems.append(f"neighbourhoods: {ons_id} appears more than once")
            continue
        seen.add(ons_id)
        out.append((window[0], window[1], ons_id, name.strip(), calls, rate))
    return out, problems, unplaced


def _sort_key(row):
    return tuple((value is None, value) for value in row)


def merge(previous, fresh, key_columns):
    """Rows of both versions, one per key (the leading `key_columns` columns): the fresh row wins, a
    row only the previous version has is kept."""
    merged = {tuple(row[:key_columns]): tuple(row) for row in previous}
    merged.update({tuple(row[:key_columns]): tuple(row) for row in fresh})
    return sorted(merged.values(), key=_sort_key)


def pull_dated(previous, fresh, pulled_on):
    """The fresh neighbourhood rows, each with the date it was pulled. A row whose figures are
    exactly what the previous version holds keeps the date it already carries: the date then says
    when a figure was first read as it stands, and a refresh of the dashboard that changes nothing
    reproduces the file instead of making a new version."""
    held = {tuple(row[:_HOOD_KEY]): row for row in previous}
    dated = []
    for row in fresh:
        before = held.get(tuple(row[:_HOOD_KEY]))
        unchanged = before is not None and tuple(before[:_HOOD_FIGURES]) == tuple(row) and before[_HOOD_FIGURES]
        dated.append((*row, before[_HOOD_FIGURES] if unchanged else pulled_on))
    return dated


def _live_pull_date(ctx):
    """The live version's own pull date, from its file name (<run>_<pulled>_<until>_<source>), or
    None. Not `ctx.active.scraped_on`: that can be a later look that found nothing new."""
    match = re.match(rf"(?:\d+_)?(\d{{8}})_\d{{8}}_{KEY}\.", os.path.basename(ctx.active.s3_key or ""))
    if not match:
        return None
    return datetime.datetime.strptime(match.group(1), "%Y%m%d").date().isoformat()


def _with_pull_dates(rows, pulled_on):
    """Neighbourhood rows of a version written before `pulled_on` existed. Only its newest window
    can be dated (that version's own pull); when an earlier window was read is not known, and
    its date stays blank."""
    if not rows:
        return []
    newest = max((row[1], row[0]) for row in rows)
    return [(*row, pulled_on if (row[1], row[0]) == newest else None) for row in rows]


def previous_sheets(ctx):
    """{sheet: rows} of the live version, {} when there is none. A sheet whose columns are not the
    ones written today is a refusal, not a silent restart of the history (the one exception: the
    neighbourhood sheet as it was written before it carried pull dates)."""
    if ctx.active is None:
        return {}
    path = os.path.join(ctx.work_dir, f"previous_{KEY}.xlsx")
    ctx.fetch_active(path)
    try:
        found = workbook.read_workbook(path)
    finally:
        os.remove(path)
    sheets = {}
    for name, (columns, _) in SHEETS.items():
        if name not in found:
            continue
        found_columns, rows = found[name]
        if name == "neighbourhoods" and tuple(found_columns) == _BEFORE_PULL_DATES:
            found_columns, rows = columns, _with_pull_dates(rows, _live_pull_date(ctx))
        if tuple(found_columns) != columns:
            raise ValueError(f"Ottawa paramedic calls: the live version's '{name}' sheet has columns "
                             f"{list(found_columns)}, expected {list(columns)}")
        sheets[name] = rows
    return sheets


def scrape(ctx):
    report = powerbi.open_report(EMBED_URL)
    refreshed_on = powerbi.last_refresh_date(report)
    if ctx.active and ctx.active.scraped_on and refreshed_on <= ctx.active.scraped_on:
        return ScrapeResult.no_new_data(
            f"OPH dashboard last refreshed {refreshed_on}, already seen {ctx.active.scraped_on}")

    weekly, problems = weekly_rows(powerbi.query_visual(report, powerbi.find_visual(report, PAGE, WEEKLY_CHART)))
    monthly, monthly_problems = monthly_rows(
        powerbi.query_visual(report, powerbi.find_visual(report, PAGE, MONTHLY_CHART)))
    problems.extend(monthly_problems)
    chart = powerbi.find_visual(report, PAGE, NEIGHBOURHOOD_CHART)
    neighbourhoods, unplaced = [], 0
    try:
        window = window_from_title(powerbi.visual_title(chart))
    except ValueError as exc:
        problems.append(str(exc))
    else:
        neighbourhoods, neighbourhood_problems, unplaced = neighbourhood_rows(powerbi.query_visual(report, chart), window)
        problems.extend(neighbourhood_problems)
    if problems:
        more = f" (+{len(problems) - _MAX_LISTED} more)" if len(problems) > _MAX_LISTED else ""
        raise ValueError("Ottawa paramedic calls: " + "; ".join(problems[:_MAX_LISTED]) + more)
    if unplaced:
        ctx.log.warning("%s: %d chart row(s) with no neighbourhood were left out", KEY, unplaced)

    previous = previous_sheets(ctx)
    fresh = {"weekly": weekly, "monthly": monthly,
             "neighbourhoods": pull_dated(previous.get("neighbourhoods", []), neighbourhoods, refreshed_on.isoformat())}
    sheets = {name: (columns, merge(previous.get(name, []), fresh[name], key_columns))
              for name, (columns, key_columns) in SHEETS.items()}

    # Data runs "until" the first day after the newest week shown.
    newest_week = datetime.date.fromisoformat(max(row[0] for row in sheets["weekly"][1]))
    data_until = newest_week + datetime.timedelta(days=7)
    path = os.path.join(ctx.work_dir, f"{refreshed_on:%Y%m%d}_{data_until:%Y%m%d}_{KEY}.xlsx")
    workbook.write_workbook(path, sheets)
    return ScrapeResult.new_data(path, data_until, refreshed_on)


# Manual run: python -m data_scraping.sources.onOttawaParamedic [live_workbook.xlsx]   (writes into ./output)
# Give it the live version's workbook to merge its history, as a scheduled scrape does.
if __name__ == "__main__":
    from data_scraping.context import ActiveMeta, ScrapeContext
    history = sys.argv[1] if len(sys.argv) > 1 else None
    active = ActiveMeta(None, None, history) if history else None
    ctx = ScrapeContext(os.path.join(os.getcwd(), "output"), active, None,
                        fetch_active=lambda key, dest: shutil.copyfile(key, dest))
    try:
        print(scrape(ctx))
    finally:
        ctx.close()
