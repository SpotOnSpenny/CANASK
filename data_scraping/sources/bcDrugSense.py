# BC Centre on Substance Use drug checking results (https://drugsense.bccsu.ubc.ca/, the "Results
# Table" tab): one row per sample people brought in to be checked, 2018 on.
#
# The page is a Dash app that sends its whole results table to the browser when it loads, so the
# table is read from that one response (about 120 MB) instead of paging through it in a browser.
# Only the columns the page SHOWS are written. The response also carries a per-sample id the table
# does not display; it is never collected.
#
# Columns are matched by the table's own column ids, never by position: the site added a Health
# Authority column in 2026, which shifted every positional reading by one. A shown column this
# module does not know is logged and left out; a missing column the cleaner reads refuses the file.
#
# Full re-read every time: the source back-fills older visits, so there is no incremental merge.
# Change check: only the first part of the response is read (the table is newest first) and the
# run stops there unless its newest visit is later than the version we already hold. A back-fill
# on its own is therefore picked up with the next new visit date.
#
# `scraped_on` is the day of the run (the source publishes no date of its own); "data until" is
# the newest visit date.
#
# No Selenium: plain HTTP, so this module imports on the web image.

# Python Standard Library Imports
import csv
import datetime
import json
import os
import re

# Internal Dependency Imports
from data_scraping.context import ScrapeResult
from data_scraping.scraping_utilities import web

KEY = "bcDrugSense"
LAYOUT_URL = "https://drugsense.bccsu.ubc.ca/_dash-layout"
# table column id -> the file's column name (the names the cleaner has always read).
COLUMNS = {
    "visit_date": "Visit Date", "health_authority": "Health Authority", "drug": "Expected Drug",
    "category": "Category", "colour": "Colour", "texture": "Texture", "FENTANYL": "Fentanyl Strip",
    "BENZO": "Benzo Strip", "MEDETOMIDINE": "Medetomidine Strip", "LSD": "LSD Strip", "FTIR": "Spectrometer",
}
FIELDS = tuple(COLUMNS)
REQUIRED = ("visit_date", "drug", "category", "colour", "texture", "FENTANYL", "BENZO", "MEDETOMIDINE", "FTIR")
_ROWS_START = '"data":[{'
_COLUMNS_START = '"columns":[{'
_FIRST_VISIT = re.compile(r'"data":\[\{[^{}]*?"visit_date":"(\d{4}-\d{2}-\d{2})"')
_HEAD_BYTES = 1 << 20
_MAX_LISTED = 10


def newest_visit(head):
    """The newest visit date, from the start of the page's data (the table is newest first).
    Raises when the table is not where it has always been: reading "unchanged" would skip the
    source forever."""
    match = _FIRST_VISIT.search(head)
    if not match:
        raise RuntimeError("the DrugSense results table was not found at the start of the page's data")
    return datetime.date.fromisoformat(match.group(1))


def read_table(text):
    """(shown column ids, records) for the results table inside the page's data. A record is one
    row's values in FIELDS order (None where the row has none): only the fields this module knows
    are kept, so the sample id is dropped here and nearly 200,000 rows stay small in memory. The
    rows are decoded one at a time; the rest of the document (charts, tooltips) is never parsed."""
    start = text.find(_ROWS_START)
    if start < 0 or text.find(_ROWS_START, start + 1) >= 0:
        raise RuntimeError("expected exactly one results table in the page's data")
    decoder, position, rows = json.JSONDecoder(), start + len('"data":['), []
    while True:
        row, position = decoder.raw_decode(text, position)
        rows.append(tuple(row.get(field) for field in FIELDS))
        if text[position] != ",":
            break
        position += 1
    at = text.find(_COLUMNS_START, position)
    if at < 0 or at - position > 200:
        raise RuntimeError("the results table's column list does not follow its rows")
    shown, _ = decoder.raw_decode(text, at + len('"columns":'))
    return [column["id"] for column in shown], rows


def tidy(shown, records):
    """(header, sorted rows, [problem strings], [shown columns left out]). Newest visits first,
    then every other column, so identical data always produces identical bytes."""
    missing = [COLUMNS[c] for c in REQUIRED if c not in shown]
    if missing:
        return [], [], [f"the results table no longer shows {', '.join(missing)} (it shows: {', '.join(shown)})"], []
    ids = [column for column in shown if column in COLUMNS]
    unknown = [column for column in shown if column not in COLUMNS]
    places = [FIELDS.index(column) for column in ids]
    date_at = ids.index("visit_date")
    rows, problems = [], []
    for record in records:
        row = tuple("" if record[place] is None else str(record[place]).strip() for place in places)
        try:
            datetime.date.fromisoformat(row[date_at])
        except ValueError:
            problems.append(f"visit date {row[date_at]!r} is not a date")
            continue
        rows.append(row)
    if not rows:
        problems.append("the results table has no rows")
    rows.sort()
    rows.sort(key=lambda row: row[date_at], reverse=True)
    return [COLUMNS[column] for column in ids], rows, problems, unknown


def scrape(ctx):
    newest = newest_visit(web.read_start(LAYOUT_URL, _HEAD_BYTES).decode("utf-8", "replace"))
    if ctx.active and ctx.active.data_until and newest <= ctx.active.data_until:
        return ScrapeResult.no_new_data(
            f"newest DrugSense visit is {newest}, active version runs to {ctx.active.data_until}")
    raw = os.path.join(ctx.work_dir, "drugsense_layout.json")
    try:
        web.download(LAYOUT_URL, raw)
        with open(raw, encoding="utf-8") as handle:
            text = handle.read()
        shown, records = read_table(text)
        del text
    finally:
        if os.path.exists(raw):
            os.remove(raw)
    header, rows, problems, unknown = tidy(shown, records)
    if problems:
        more = f" (+{len(problems) - _MAX_LISTED} more)" if len(problems) > _MAX_LISTED else ""
        raise RuntimeError("DrugSense table refused: " + "; ".join(problems[:_MAX_LISTED]) + more)
    if unknown:
        ctx.log.warning("%s: the table shows column(s) this scraper does not collect: %s", KEY, ", ".join(unknown))
    data_until = datetime.date.fromisoformat(rows[0][header.index("Visit Date")])
    if data_until != newest:
        # The cheap check reads the first row only, so it is only right while that row is the newest.
        raise RuntimeError(f"the table is no longer newest first (first row {newest}, newest visit {data_until})")
    scraped_on = datetime.date.today()
    path = os.path.join(ctx.work_dir, f"{scraped_on:%Y%m%d}_{data_until:%Y%m%d}_{KEY}.csv")
    with open(path, "w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle, lineterminator="\n")
        writer.writerow(header)
        writer.writerows(rows)
    return ScrapeResult.new_data(path, data_until, scraped_on)


# Manual run: python -m data_scraping.sources.bcDrugSense  (writes into ./output)
if __name__ == "__main__":
    from data_scraping.context import ScrapeContext
    print(scrape(ScrapeContext(os.path.join(os.getcwd(), "output"), None, None)))
