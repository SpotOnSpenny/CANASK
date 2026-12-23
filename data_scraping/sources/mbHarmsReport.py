# Manitoba Health's "Substance-related Harms Surveillance Report"
# (https://manitoba.ca/mh/srh-public-report.html), updated in the middle of each quarter.
#
# The report is one web page whose charts carry their own numbers: each is drawn in the browser
# from a block of data embedded in the page. This reads those blocks for the quarterly charts
# named in FIGURES and writes one tidy CSV: figure, series, quarter ("2026-Q3"), value. The values
# are the report's own; nothing is derived.
#
# A chart is found by words in its title, not its number, so a renumbered report still reads. A
# named chart that is missing, or matched twice, refuses the whole file. The report's two
# age-and-sex charts and its neighbourhood-cluster map have other shapes and are not collected.
#
# Change check: the page states "Data Updated: <date>" near its end, so the page is read whole
# (about 5 MB) and nothing is written unless that date is later than the version we hold
# (`scraped_on` is that date).
#
# "Data until" is the last day of the newest quarter any collected chart reaches.
#
# No Selenium: plain HTTP, so this module imports on the web image.

# Python Standard Library Imports
import calendar
import csv
import datetime
import html
import json
import os
import re

# Internal Dependency Imports
from data_scraping.context import ScrapeResult
from data_scraping.scraping_utilities import web

KEY = "mbHarmsReport"
URL = "https://manitoba.ca/mh/srh-public-report.html"
MIN_QUARTERS = 8
# (our name for the chart, words its title must contain, the series name for a chart with one
# unnamed line, series the chart must have)
FIGURES = (
    ("deaths", "number of substance-related deaths in manitoba", None, ("Confirmed Fatalities",)),
    ("hospitalizations", "number of substance-related hospitalizations in manitoba", None, ("Total",)),
    ("ed_visits", "number of substance-related emergency department visits in manitoba", None, ("Total",)),
    ("overdose_ed_visits", "number of overdose-related emergency department visits in manitoba", "Total", ()),
    ("wfps_incidents", "number of substance-related incidents in winnipeg", None, ("Opioids", "Total")),
    ("wfps_naloxone_patients", "number of patients in winnipeg received naloxone", "Total", ()),
    ("take_home_naloxone_kits", "number of take-home naloxone kits distributed", None, ("Winnipeg", "Total")),
)
_WIDGET = re.compile(r'<script type="application/json" data-for="htmlwidget-[^"]*">(.*?)</script>', re.S)
_UPDATED = re.compile(r"Data Updated:\s*([A-Z][a-z]+ \d{1,2}, \d{4})")
_QUARTER = re.compile(r"Q([1-4])-(\d{4})")


def updated_on(page):
    """The report's own "Data Updated" date. Raises when the page states none."""
    found = _UPDATED.search(re.sub(r"<[^>]+>", " ", page))
    if not found:
        raise RuntimeError("the Manitoba report no longer states a 'Data Updated' date")
    return datetime.datetime.strptime(found.group(1), "%B %d, %Y").date()


def _plain(text):
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", text or ""))).strip()


def charts(page):
    """[(title in plain lower-case words, [trace, ...])] for every chart drawn from embedded data."""
    found = []
    for raw in _WIDGET.findall(page):
        try:
            widget = json.loads(raw).get("x")
        except ValueError:
            continue
        if not isinstance(widget, dict) or not isinstance(widget.get("data"), list):
            continue   # the report's map is another kind of widget
        title = (widget.get("layout") or {}).get("title")
        title = title.get("text") if isinstance(title, dict) else title
        found.append((_plain(title).lower(), widget["data"]))
    return found


def quarter_key(label):
    """"Q3-2026" -> "2026-Q3"."""
    match = _QUARTER.fullmatch(str(label).strip())
    if not match:
        raise ValueError(f"not a quarter: {label!r}")
    return f"{match.group(2)}-Q{match.group(1)}"


def read_figures(page):
    """(rows, problems): sorted (figure, series, quarter, value) rows for FIGURES."""
    rows, problems, available = [], [], charts(page)
    for figure, words, unnamed, needed in FIGURES:
        matches = [traces for title, traces in available if words in title]
        if len(matches) != 1:
            problems.append(f"{figure}: {len(matches)} charts are titled '{words}' (expected one)")
            continue
        series = {}
        for trace in matches[0]:
            name = _plain(trace.get("name")) or unnamed
            xs, ys = trace.get("x"), trace.get("y")
            if not name or not isinstance(xs, list) or not isinstance(ys, list) or len(xs) != len(ys):
                problems.append(f"{figure}: a series cannot be read (name {trace.get('name')!r})")
                continue
            if name in series:
                problems.append(f"{figure}: two series are named '{name}'")
                continue
            points = {}
            for label, value in zip(xs, ys):
                try:
                    quarter = quarter_key(label)
                except ValueError as exc:
                    problems.append(f"{figure} / {name}: {exc}")
                    continue
                if value is None:
                    continue   # a quarter the report leaves empty stays out
                if isinstance(value, bool) or not isinstance(value, (int, float)) or value < 0 or quarter in points:
                    problems.append(f"{figure} / {name}: {quarter} cannot be read ({value!r})")
                    continue
                points[quarter] = value
            if len(points) < MIN_QUARTERS:
                problems.append(f"{figure} / {name}: only {len(points)} quarters")
            series[name] = points
        problems += [f"{figure}: no '{name}' series (it has: {', '.join(sorted(series))})"
                     for name in needed if name not in series]
        rows += [(figure, name, quarter, value) for name, points in series.items() for quarter, value in points.items()]
    return sorted(rows), problems


def quarter_end(key):
    year, quarter = int(key[:4]), int(key[-1])
    return datetime.date(year, quarter * 3, calendar.monthrange(year, quarter * 3)[1])


def scrape(ctx):
    page = web.get(URL).decode("utf-8", errors="replace")
    scraped_on = updated_on(page)
    if ctx.active and ctx.active.scraped_on and scraped_on <= ctx.active.scraped_on:
        return ScrapeResult.no_new_data(
            f"Manitoba report last updated {scraped_on}, active version {ctx.active.scraped_on}")
    rows, problems = read_figures(page)
    if problems:
        raise RuntimeError("the Manitoba report cannot be read: " + "; ".join(problems))
    until = quarter_end(max(row[2] for row in rows))
    path = os.path.join(ctx.work_dir, f"{scraped_on:%Y%m%d}_{until:%Y%m%d}_{KEY}.csv")
    with open(path, "w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle, lineterminator="\n")
        writer.writerow(("figure", "series", "quarter", "value"))
        writer.writerows(rows)
    return ScrapeResult.new_data(path, until, scraped_on)


# Manual run: python -m data_scraping.sources.mbHarmsReport  (writes into ./output)
if __name__ == "__main__":
    from data_scraping.context import ScrapeContext
    print(scrape(ScrapeContext(os.path.join(os.getcwd(), "output"), None, None)))
