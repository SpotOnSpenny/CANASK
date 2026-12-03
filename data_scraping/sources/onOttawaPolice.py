# Ottawa Police Service open data: police calls for service where an overdose was suspected
# (https://data.ottawapolice.ca, "Overdose Calls Open Data"). A line list, one row per call, 2017 on,
# refreshed about once a year.
#
# The file stays a raw line list -- reported_date, day_of_week, year, narcan_administered -- sorted so
# identical data always hashes identically; rolling it up to weeks is the cleaner's job. OBJECTID is
# dropped: it is not stable across the source's republishes and would change the hash on its own.
#
# Change check: one metadata request per run; rows are pulled only when the table's data was edited
# after the version we already hold (`scraped_on` is the source's last-edit date, UTC).
#
# Dates: REP_DATE is local midnight stored as 04:00/05:00 UTC, so its UTC date is the local date.
# Every row is cross-checked against the source's own Day of Week and Year columns, which catches a
# timezone or schema change instead of silently shifting calls by a day.
#
# Reading the file: narcan_administered is "Yes" / "No" / "N/A" (only recorded from Sept 2020;
# earlier rows are all "N/A"). pandas reads "N/A" as missing by default -- a cleaner that needs the
# distinction must pass keep_default_na=False.
#
# No Selenium: plain HTTP via scraping_utilities.arcgis, so this module imports on the web image.

# Python Standard Library Imports
import csv
import datetime
import os

# Internal Dependency Imports
from data_scraping.context import ScrapeResult
from data_scraping.scraping_utilities import arcgis

KEY = "onOttawaPolice"
LAYER = "https://services7.arcgis.com/2vhcNzw0NfUwAD3d/arcgis/rest/services/Overdose_Open_Data/FeatureServer/0"
DATE_FIELD, DOW_FIELD, YEAR_FIELD, NARCAN_FIELD = "REP_DATE", "DOW", "YEAR", "NARCAN_ADM"
COLUMNS = ("reported_date", "day_of_week", "year", "narcan_administered")
_WEEKDAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")
_MAX_LISTED = 10


def _text(value):
    return "" if value is None else str(value).strip()


def tidy(features):
    """The calls as ([(reported_date, day_of_week, year, narcan_administered)], [problem strings]).
    A row whose date is not a timestamp, or disagrees with the source's own weekday or year, is a
    problem -- the caller refuses to write a file when there is any."""
    if not features:
        return [], ["the table returned no rows"]
    missing = [field for field in (DATE_FIELD, DOW_FIELD, YEAR_FIELD, NARCAN_FIELD) if field not in features[0]]
    if missing:
        return [], [f"field(s) {', '.join(missing)} missing (the table has: {', '.join(sorted(features[0]))})"]
    rows, problems = [], []
    for attrs in features:
        stamp = attrs.get(DATE_FIELD)
        if isinstance(stamp, bool) or not isinstance(stamp, (int, float)):
            problems.append(f"reported date {stamp!r} is not a timestamp")
            continue
        day = arcgis.epoch_ms_date(stamp)
        weekday, year = _text(attrs.get(DOW_FIELD)), attrs.get(YEAR_FIELD)
        if weekday != _WEEKDAYS[day.weekday()]:
            problems.append(f"{day} is a {_WEEKDAYS[day.weekday()]} but the source says {weekday!r}")
        elif year != day.year:
            problems.append(f"{day} is listed under year {year!r}")
        else:
            rows.append((day, weekday, day.year, _text(attrs.get(NARCAN_FIELD))))
    return rows, problems


def write_csv(path, rows):
    """Sorted, fixed line endings: identical data always produces an identical file (and hash)."""
    with open(path, "w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle, lineterminator="\n")
        writer.writerow(COLUMNS)
        for day, weekday, year, narcan in sorted(rows):
            writer.writerow((day.isoformat(), weekday, year, narcan))


def scrape(ctx):
    edited_on = arcgis.last_edit_date(arcgis.layer_info(LAYER))
    if ctx.active and ctx.active.scraped_on and edited_on <= ctx.active.scraped_on:
        return ScrapeResult.no_new_data(
            f"Ottawa Police table last edited {edited_on}, active version {ctx.active.scraped_on}")

    rows, problems = tidy(arcgis.query_all(LAYER, "OBJECTID"))
    if problems:
        more = f" (+{len(problems) - _MAX_LISTED} more)" if len(problems) > _MAX_LISTED else ""
        raise ValueError("Ottawa Police overdose calls: " + "; ".join(problems[:_MAX_LISTED]) + more)

    # Data runs "until" the first day after the newest reported call.
    data_until = max(day for day, _, _, _ in rows) + datetime.timedelta(days=1)
    path = os.path.join(ctx.work_dir, f"{edited_on:%Y%m%d}_{data_until:%Y%m%d}_{KEY}.csv")
    write_csv(path, rows)
    return ScrapeResult.new_data(path, data_until, edited_on)


# Manual run: python -m data_scraping.sources.onOttawaPolice  (writes into ./output)
if __name__ == "__main__":
    from data_scraping.context import ScrapeContext
    ctx = ScrapeContext(os.path.join(os.getcwd(), "output"), None, None)
    try:
        print(scrape(ctx))
    finally:
        ctx.close()
