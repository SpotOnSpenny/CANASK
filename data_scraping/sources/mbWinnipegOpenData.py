# Winnipeg open data (data.winnipeg.ca): the Winnipeg Fire Paramedic Service's two substance
# tables, read through the portal's own API and kept ROW BY ROW, one sheet each:
#
#   substance_use  "Substance Use" (6x82-bz5y): one row per patient and substance a paramedic crew
#                  recorded (Alcohol, Cocaine, Crystal Meth, Marijuana, Opioids).
#   naloxone       "Naloxone Administrations" (qd6b-q49i): one row per patient given naloxone, with
#                  the number of doses.
#
# Both carry the incident number and the patient number, so a patient with two substances is two
# rows that can be counted once, and a naloxone row can be matched to its substance rows. They
# are kept for that reason. The cleaner (data_viz/municipal_cleaners.py) counts patients, never
# rows.
#
# Rows start at START (2023): the neighbourhood is recorded on nearly every row from then on, and
# on about a third of the rows before 2022.
#
# The file is every published column we name in TABLES, rows sorted, so identical data always
# hashes identically. The portal's misspelt "naxolone_administrations" is written correctly.
#
# Change check: one metadata request per table; rows are pulled only when the later of the two
# "rows updated" dates is after the version we already hold (`scraped_on` is that date, UTC). The
# tables are updated daily, so most nights there is a new version.
#
# "Data until" is the newest dispatch date in either table.
#
# No Selenium: plain HTTP, so this module imports on the web image.

# Python Standard Library Imports
import datetime
import os
from dataclasses import dataclass

# Internal Dependency Imports
from data_scraping.context import ScrapeResult
from data_scraping.scraping_utilities import web
from data_scraping.scraping_utilities.workbook import write_workbook

KEY = "mbWinnipegOpenData"
PORTAL = "https://data.winnipeg.ca"
START = datetime.date(2023, 1, 1)
PAGE = 10000


def _text(value):
    return str(value).strip() or None


def _whole(value):
    number = float(value)
    if not number.is_integer() or number < 0:
        raise ValueError(f"not a whole number: {value!r}")
    return int(number)


@dataclass(frozen=True)
class Table:
    sheet: str
    dataset: str
    fields: tuple        # (the portal's field, our column, converter); dispatch_date is handled apart
    key: tuple           # the columns that identify a row: a repeat is reported, not dropped

    @property
    def columns(self):
        return ("incident_number", "patient_number", "dispatch_date", "dispatch_time",
                *(column for _, column, _ in self.fields))


_PLACE = (("ward", "ward", _text), ("neighbourhood_id", "neighbourhood_id", _text),
          ("neighbourhood", "neighbourhood", _text))
TABLES = (
    Table("substance_use", "6x82-bz5y",
          (("age", "age", _text), ("gender", "gender", _text), ("substance", "substance", _text), *_PLACE),
          key=("incident_number", "patient_number", "substance")),
    Table("naloxone", "qd6b-q49i",
          (("age", "age", _text), ("gender", "gender", _text), *_PLACE,
           ("naxolone_administrations", "naloxone_administrations", _whole)),
          key=("incident_number", "patient_number")),
)
# A row without one of these cannot be counted or dated.
_ALWAYS = ("incident_number", "patient_number", "dispatch_date")


def rows_updated(view):
    """The UTC date a table's rows last changed. Raises when the portal reports none."""
    stamp = view.get("rowsUpdatedAt")
    if isinstance(stamp, bool) or not isinstance(stamp, (int, float)):
        raise RuntimeError(f"the Winnipeg portal reports no 'rows updated' time for {view.get('name')!r}")
    return datetime.datetime.fromtimestamp(stamp, datetime.timezone.utc).date()


def missing_fields(table, view):
    """The portal fields this table needs that its metadata no longer lists."""
    published = {column["fieldName"] for column in view.get("columns", [])}
    needed = (*_ALWAYS, *(field for field, _, _ in table.fields))
    return [field for field in needed if field not in published]


def fetch_rows(dataset):
    """Every row from START on, paged in a fixed order, checked against the portal's own count."""
    url = f"{PORTAL}/resource/{dataset}.json"
    where = f"dispatch_date >= '{START.isoformat()}'"
    rows = []
    while True:
        page = web.get_json(url, fields={"$where": where, "$limit": PAGE, "$offset": len(rows), "$order": ":id"})
        rows.extend(page)
        if len(page) < PAGE:
            break
    expected = int(web.get_json(url, fields={"$select": "count(*) as n", "$where": where})[0]["n"])
    if len(rows) != expected:
        raise RuntimeError(f"read {len(rows)} rows of {dataset} but the portal counts {expected}")
    return rows


def tidy(table, records):
    """(rows, problems, repeats): the records as sorted tuples in `table.columns` order, what is
    wrong with them, and how many repeat an earlier row's key. A field the portal leaves out of a
    row is an empty cell."""
    rows, problems, seen, repeats = [], [], set(), 0
    for record in records:
        label = f"{table.sheet} {record.get('incident_number')}/{record.get('patient_number')}"
        absent = [field for field in _ALWAYS if not str(record.get(field) or "").strip()]
        if absent:
            problems.append(f"{label}: no {', '.join(absent)}")
            continue
        try:
            when = datetime.datetime.fromisoformat(record["dispatch_date"])
            row = {"incident_number": str(record["incident_number"]).strip(),
                   "patient_number": _whole(record["patient_number"]),
                   "dispatch_date": when.date().isoformat(), "dispatch_time": when.time().isoformat("seconds")}
            for field, column, convert in table.fields:
                value = record.get(field)
                row[column] = None if value is None else convert(value)
        except ValueError as exc:
            problems.append(f"{label}: {exc}")
            continue
        if when.date() < START:
            problems.append(f"{label}: dispatched {when.date()}, before {START}")
            continue
        identity = tuple(row[column] for column in table.key)
        repeats += identity in seen
        seen.add(identity)
        rows.append(tuple(row[column] for column in table.columns))
    rows.sort(key=lambda row: tuple("" if cell is None else str(cell) for cell in row))
    return rows, problems, repeats


def newest_day(sheets):
    days = [row[columns.index("dispatch_date")] for columns, rows in sheets.values() for row in rows]
    if not days:
        raise RuntimeError("the Winnipeg tables returned no rows")
    return datetime.date.fromisoformat(max(days))


def scrape(ctx):
    views = {table.sheet: web.get_json(f"{PORTAL}/api/views/{table.dataset}.json") for table in TABLES}
    scraped_on = max(rows_updated(view) for view in views.values())
    if ctx.active and ctx.active.scraped_on and scraped_on <= ctx.active.scraped_on:
        return ScrapeResult.no_new_data(
            f"Winnipeg tables last updated {scraped_on}, active version {ctx.active.scraped_on}")
    sheets, problems = {}, []
    for table in TABLES:
        gone = missing_fields(table, views[table.sheet])
        if gone:
            problems.append(f"{table.sheet}: the portal no longer publishes {', '.join(gone)}")
            continue
        rows, wrong, repeats = tidy(table, fetch_rows(table.dataset))
        problems += wrong
        if repeats:
            ctx.log.warning("%s: %d row(s) repeat an earlier row's %s", table.sheet, repeats, " + ".join(table.key))
        sheets[table.sheet] = (table.columns, rows)
    if problems:
        shown = "; ".join(problems[:20]) + (f"; and {len(problems) - 20} more" if len(problems) > 20 else "")
        raise RuntimeError(f"the Winnipeg tables cannot be used: {shown}")
    until = newest_day(sheets)
    path = os.path.join(ctx.work_dir, f"{scraped_on:%Y%m%d}_{until:%Y%m%d}_{KEY}.xlsx")
    write_workbook(path, sheets)
    return ScrapeResult.new_data(path, until, scraped_on)


# Manual run: python -m data_scraping.sources.mbWinnipegOpenData  (writes into ./output)
if __name__ == "__main__":
    from data_scraping.context import ScrapeContext
    print(scrape(ScrapeContext(os.path.join(os.getcwd(), "output"), None, None)))
