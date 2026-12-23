# The Alberta substance use surveillance system: every chart of the province's public dashboard, at
# every choice its dropdowns and button bars offer (month / quarter / year / week; province / zone /
# municipality; count / rate; each drug group).
#
# The dashboard is a SAS Visual Analytics report open to guests. It draws its tables on a <canvas>,
# so there is nothing to read in the page; scraping_utilities/sasva.py reads it the way the page
# itself does, over plain HTTP, replaying only the page's own queries (see that module's header for
# the rule and why). No Selenium.
#
# One workbook per pull: an `index` sheet, then one sheet per chart in long format -- a column per
# dropdown, then the chart's own columns -- so month rows and year rows sit side by side, told apart
# by the "Time" column. A dropdown whose field the chart already shows as a column (a Year dropdown
# on a chart with a Year column) is written once, where the chart has it. Nothing in the workbook is
# a date of ours: a table reloaded with the same figures must produce the same bytes, so the pipeline
# calls it "no new data".
#
# Collected ahead of its cleaner: no TARGET_SOURCES entry reads it yet, so a publish rebuilds nothing.

import dataclasses
import datetime
import os
import time
from zoneinfo import ZoneInfo

from data_scraping.context import ScrapeResult
from data_scraping.scraping_utilities import sasva, workbook

KEY = "abSubstanceSurveillance"
# The one form of the link the site's proxy accepts (any other sectionIndex answers "Your request is
# not valid").
URL = ("https://healthanalytics.alberta.ca/SASVisualAnalytics/?reportUri=%2Freports%2Freports%2F"
       "1bbb695d-14b1-4346-b66e-d401a40f53e6&sectionIndex=0&sso_guest=true&reportViewOnly=true"
       "&reportContextBar=false&sas-welcome=false")


@dataclasses.dataclass(frozen=True)
class Sheet:
    element: str        # the chart's id in the report
    columns: dict       # column -> "text" | "number": what the file contract requires
    min_rows: int


# The two ODP pages show one tile per year; Alberta adds a tile (a new chart) each January.
_CLIENTS_TILE = {"Site": "text", "Activity Type": "text", "Year": "number", "Unique clients": "number"}
_TESTS_TILE = {"Indicator": "text", "Year": "number", "Annual average": "number"}

# Sheet name -> the chart it holds. A chart on the dashboard that is not listed here is still
# collected, under its own id, and reported; a listed chart that is gone refuses the file.
# Row floors are half of what the 2026-12-22 pull held.
SHEETS = {
    "odp_clients_2018": Sheet("ve37144", _CLIENTS_TILE, 8),
    "odp_clients_2019": Sheet("ve37164", _CLIENTS_TILE, 9),
    "odp_clients_2020": Sheet("ve37177", _CLIENTS_TILE, 9),
    "odp_clients_2021": Sheet("ve37188", _CLIENTS_TILE, 10),
    "odp_clients_2022": Sheet("ve37199", _CLIENTS_TILE, 10),
    "odp_clients_2023": Sheet("ve37210", _CLIENTS_TILE, 14),
    "odp_clients_2024": Sheet("ve37221", _CLIENTS_TILE, 14),
    "odp_clients_2025": Sheet("ve41494", _CLIENTS_TILE, 14),
    "odp_clients_2026": Sheet("ve48020", _CLIENTS_TILE, 14),
    "odp_clients_monthly": Sheet("ve37003", {
        "Site": "text", "Activity Type": "text", "Month": "text", "Year": "number",
        "Unique clients": "number"}, 1074),
    "odp_tests_average_2018": Sheet("ve6790", _TESTS_TILE, 1),
    "odp_tests_average_2019": Sheet("ve6810", _TESTS_TILE, 1),
    "odp_tests_average_2020": Sheet("ve6823", _TESTS_TILE, 1),
    "odp_tests_average_2021": Sheet("ve11346", _TESTS_TILE, 1),
    "odp_tests_average_2022": Sheet("ve17914", _TESTS_TILE, 1),
    "odp_tests_average_2023": Sheet("ve27183", _TESTS_TILE, 1),
    "odp_tests_average_2024": Sheet("ve39664", _TESTS_TILE, 1),
    "odp_tests_average_2025": Sheet("ve41507", _TESTS_TILE, 1),
    "odp_tests_average_2026": Sheet("ve48033", _TESTS_TILE, 1),
    "odp_tests_monthly": Sheet("ve6765", {
        "Indicator": "text", "Month": "text", "Year": "number", "Percent of samples": "number",
        "Annual average": "number"}, 153),
    "deaths_rates": Sheet("ve8448", {
        "Time": "text", "Geo": "text", "Drug group": "text", "Zone": "text", "Year": "number",
        "Time Period": "text", "Rate per 100,000 person years": "number"}, 7228),
    "deaths_counts": Sheet("ve11772", {
        "Time": "text", "Geo": "text", "Drug group": "text", "Zone": "text", "Year": "number",
        "Time Period": "text", "Deaths (counts)": "number"}, 7228),
    "deaths_by_age": Sheet("ve8550", {
        "Year": "number", "Drug group": "text", "Age group": "text", "Deaths": "number"}, 792),
    "deaths_by_sex": Sheet("ve8556", {
        "Year": "number", "Drug group": "text", "Sex": "text", "Deaths": "number"}, 88),
    "deaths_by_age_and_sex": Sheet("ve8562", {
        "Drug group": "text", "Age group": "text", "Sex": "text", "Year": "number", "Deaths": "number"}, 1584),
    "polysubstance_deaths": Sheet("ve6590", {
        "Year": "number", "Zone": "text", "Drug group": "text", "Total": "number"}, 263),
    "polysubstance_percent": Sheet("ve6619", {
        "Year": "number", "Zone": "text", "Drug group": "text", "Substance": "text", "percent": "number"}, 3945),
    "opioid_death_locations": Sheet("ve13891", {
        "Geography": "text", "Location": "text", "Year": "number", "Quarter": "text", "Location type": "text",
        "Percent": "number"}, 883),
    "health_use_non_pharmaceutical": Sheet("ve9558", {"Service": "text", "Percent": "number"}, 4),
    "health_use_pharmaceutical": Sheet("ve9581", {"Service": "text", "Percent": "number"}, 4),
    "ed_hosp_icd10_codes": Sheet("ve1972", {
        "Substance": "text", "COUNT_TYPE": "text", "GEO": "text", "ICD 10": "text"}, 14),
    "ed_visits": Sheet("ve1984", {
        "Substance": "text", "COUNT_TYPE": "text", "GEO": "text", "Year": "number", "Location": "text",
        "Quarter": "text", "Count or Rate per 100,000 (based on selection above)": "number"}, 1764),
    "hospitalizations": Sheet("ve1994", {
        "Substance": "text", "COUNT_TYPE": "text", "GEO": "text", "Year": "number", "Location": "text",
        "Quarter": "text", "Count or Rate per 100,000 (based on selection above)": "number"}, 1764),
    "ems_weekly": Sheet("ve12515", {
        "Level": "text", "Year": "number", "Week": "text", "Location": "text",
        "EMS responses to opioid related events": "number"}, 1868),
    "ems_monthly_yearly": Sheet("ve28041", {
        "TIME": "text", "COUNT_TYPE": "text", "Level": "text", "Time period": "text", "Year": "number",
        "Location": "text", "EMS responses": "number"}, 964),
    "opioid_dispensing": Sheet("ve2805", {
        "GEO": "text", "OPIOID_NAME": "text", "COUNT_TYPE": "text", "Zone": "text", "Year": "number",
        "Quarter": "text", "Count or Rate per 100,000 (based on selection above)": "number"}, 3479),
    "oat_dispensing": Sheet("ve2054", {
        "COUNT_TYPE": "text", "TYPE": "text", "GEO": "text", "Zone": "text", "Year": "number", "Quarter": "text",
        "Unique individuals (count or rate per 100,000 based on selection above)": "number"}, 1157),
    "naloxone_kits": Sheet("ve2174", {
        "Zone": "text", "Quarter": "text", "Year": "number", "Community site kits": "number",
        "Pharmacy kits": "number"}, 126),
    "naloxone_sites": Sheet("ve2145", {
        "Site": "text", "Calgary": "number", "Central": "number", "Edmonton": "number", "North": "number",
        "South": "number", "Total": "number"}, 9),
    "scs_visits": Sheet("ve1145", {
        "Quarter": "text", "Count_type": "text", "Site": "text", "Visits": "number"}, 85),
    "scs_visitors": Sheet("ve1242", {
        "Site": "text", "Quarter": "text", "Year": "number", "Visitors": "number"}, 85),
    "scs_adverse_events": Sheet("ve1272", {
        "Event type": "text", "Year": "number", "Site": "text", "Quarter": "text",
        "Adverse events attended to": "number"}, 313),
    "scs_adverse_events_vs_visits": Sheet("ve1297", {
        "Visits": "number", "Adverse events attended to": "number", "Site": "text", "Quarter": "text"}, 313),
}

INDEX = "index"
# `fractions`: the columns the dashboard shows as a percentage. The service answers 85.2% as 0.852
# and says so only in the column's format, which a sheet of numbers cannot carry.
INDEX_COLUMNS = ("sheet", "element", "page", "title", "source_table", "dropdowns", "fractions", "rows")

# "Data until": the newest month of provincial deaths, any substance (deaths overview, counts).
_DEATHS_ELEMENT = "ve11772"
_DEATHS_SERIES = {"Geo": "Alberta", "Time": "Month", "Zone": "Alberta", "Drug group": "Any substance"}
# The day a change was made is Alberta's day. In UTC an evening load is already "tomorrow", and a fix
# made the next morning would then carry the same date and look already seen.
_ALBERTA = ZoneInfo("America/Edmonton")
_MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")


def sheet_name(element):
    """The sheet a chart is written to: its listed name, or its own id if nobody has named it."""
    return next((name for name, sheet in SHEETS.items() if sheet.element == element), element)


def pull(report, log, loaded):
    """{sheet: (columns, rows)} for every chart the report places, the index first. `loaded` is
    when each source table was loaded as the first look found it (sasva.table_dates): a chart that
    answers from another load means the table was reloaded while the pull ran."""
    on_dashboard = {chart.element for chart in report.charts}
    gone = [f"{name} ({sheet.element})" for name, sheet in SHEETS.items() if sheet.element not in on_dashboard]
    if gone:
        raise ValueError(f"{KEY}: chart(s) the dashboard no longer has: {', '.join(gone)}")
    sheets, index = {}, []
    for position, chart in enumerate(report.charts, 1):
        name = sheet_name(chart.element)
        if name == chart.element:
            log.warning("%s: chart %s (%s, page %r) has no sheet name yet; collected under its id",
                        KEY, chart.element, chart.title or "untitled", chart.page)
        table = sasva.chart_rows(report, chart)
        if table.table_modified and table.table_modified != loaded[chart.table]:
            # The file would mix two loads under the older one's date, and the newer load would then
            # look already seen. Nothing is written; the next run starts clean.
            raise RuntimeError(f"{KEY}: table {chart.table!r} was reloaded while the dashboard was being read "
                               f"({loaded[chart.table]:%Y-%m-%d %H:%M} then {table.table_modified:%Y-%m-%d %H:%M} UTC); run again")
        sheets[name] = (table.columns, table.rows)
        # One line per chart in the worker's log: a full pull takes a quarter of an hour.
        log.info("%s: %d of %d: %s, %d rows (%d requests so far)",
                 KEY, position, len(report.charts), name, len(table.rows), report.requests)
        dropdowns = "; ".join(table.dropdowns)
        fractions = "; ".join(column for column, form in zip(table.columns, table.formats)
                              if form and form.upper().startswith("PERCENT"))
        index.append((name, chart.element, chart.page, chart.title, chart.table, dropdowns or None,
                      fractions or None, len(table.rows)))
    return {INDEX: (INDEX_COLUMNS, index), **sheets}


def data_until(sheets):
    """The first day of the newest month that has a provincial deaths figure."""
    columns, rows = sheets[sheet_name(_DEATHS_ELEMENT)]
    needed = [*_DEATHS_SERIES, "Year", "Time Period", "Deaths (counts)"]
    missing = [column for column in needed if column not in columns]
    if missing:
        raise ValueError(f"{KEY}: the monthly deaths chart has no {missing[0]!r} column")
    at = {column: columns.index(column) for column in needed}
    months = []
    for row in rows:
        if any(row[at[column]] != value for column, value in _DEATHS_SERIES.items()) or row[at["Deaths (counts)"]] is None:
            continue
        month = row[at["Time Period"]]
        if month not in _MONTHS:
            raise ValueError(f"{KEY}: the monthly deaths chart has a month this reader cannot read: {month!r}")
        months.append(datetime.date(int(row[at["Year"]]), _MONTHS.index(month) + 1, 1))
    if not months:
        raise ValueError(f"{KEY}: no monthly deaths for {_DEATHS_SERIES}; cannot tell how far the data runs")
    return max(months)


def scrape(ctx):
    started = time.monotonic()
    report = sasva.open_report(URL)
    loaded = sasva.table_dates(report)
    # The newest thing the source says about itself: a table reload or an edit to the report. (Whole
    # days, like the pipeline's own dates: a second change on a day already pulled waits for the next.)
    changed = max([report.modified, *loaded.values()])
    seen_on = changed.astimezone(_ALBERTA).date()
    if ctx.active and ctx.active.scraped_on and seen_on <= ctx.active.scraped_on:
        ctx.log.info("%s: nothing new (last changed %s, already seen %s); %d requests",
                     KEY, seen_on, ctx.active.scraped_on, report.requests)
        return ScrapeResult.no_new_data(
            f"Alberta dashboard last changed {seen_on}, already seen {ctx.active.scraped_on}")

    ctx.log.info("%s: changed %s; reading %d charts (about 15 minutes)", KEY, seen_on, len(report.charts))
    sheets = pull(report, ctx.log, loaded)
    until = data_until(sheets)
    os.makedirs(ctx.work_dir, exist_ok=True)
    path = os.path.join(ctx.work_dir, f"{seen_on:%Y%m%d}_{until:%Y%m%d}_{KEY}.xlsx")
    workbook.write_workbook(path, sheets)
    ctx.log.info("%s: %d sheets, %d rows, %d requests, %.0f s; tables loaded %s to %s, report edited %s",
                 KEY, len(sheets) - 1, sum(len(rows) for name, (_, rows) in sheets.items() if name != INDEX),
                 report.requests, time.monotonic() - started, f"{min(loaded.values()):%Y-%m-%d}",
                 f"{max(loaded.values()):%Y-%m-%d}", f"{report.modified:%Y-%m-%d}")
    return ScrapeResult.new_data(path, until, seen_on)


# Manual run: python -m data_scraping.sources.abSubstanceSurveillance [--out DIR]   (default ./output)
# A full pull is a few thousand small requests, one at a time.
if __name__ == "__main__":
    import argparse
    import logging

    from data_scraping.context import ScrapeContext

    parser = argparse.ArgumentParser(description="Pull the Alberta substance use surveillance dashboard into one workbook.")
    parser.add_argument("--out", default="output", help="folder to write the workbook into")
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    outcome = scrape(ScrapeContext(parser.parse_args().out, None, logging.getLogger(KEY)))
    print(outcome.path)
    for name, (columns, rows) in workbook.read_workbook(outcome.path).items():
        print(f"  {name:31} {len(rows):7} rows  {columns}")
