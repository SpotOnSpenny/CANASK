# Nova Scotia open data: "Numbers and rates of substance-related fatalities in Nova Scotia"
# (data.novascotia.ca, dataset iu6y-z4n3), read through the portal's own API.
#
# The file is the whole table, every published column, cells as text exactly as the portal sends
# them, rows sorted so identical data always hashes identically. The table is small (about 7,000
# rows), so it is re-read whole whenever the portal says it changed.
#
# Change check: one metadata request per run; rows are pulled only when the portal's "rows
# updated" date is later than the version we already hold (`scraped_on` is that date, UTC). The
# portal sometimes re-stamps a table without changing it; the pipeline then finds the file
# identical and keeps the live version.
#
# "Data until" is the first day of the newest month that has an all-substances total, which is
# how this source has always been dated here.
#
# No Selenium: plain HTTP, so this module imports on the web image.

# Python Standard Library Imports
import csv
import datetime
import os

# Internal Dependency Imports
from data_scraping.context import ScrapeResult
from data_scraping.scraping_utilities import web

KEY = "nsRatesFatalities"
DATASET = "iu6y-z4n3"
PORTAL = "https://data.novascotia.ca"
PAGE = 5000
# What the cleaner reads (generate_visuals.v1_ns_rates_fatalities_export_clean) plus the month
# column the file is dated from. A table without one of these is refused.
REQUIRED = ("year", "health_zone_of_residence", "quarter", "year_month", "drug_type", "manner_of_death",
            "sex", "frequency", "rate_per_100_000_population_annualized_for_quarterly_data")
TOTAL_DRUG_TYPE = "Total - all substances (plus suspect cases)"


def rows_updated(view):
    """The UTC date the table's rows last changed. Raises when the portal reports none."""
    stamp = view.get("rowsUpdatedAt")
    if isinstance(stamp, bool) or not isinstance(stamp, (int, float)):
        raise RuntimeError("the Nova Scotia portal reports no 'rows updated' time for the table")
    return datetime.datetime.fromtimestamp(stamp, datetime.timezone.utc).date()


def columns_of(view):
    """The table's published columns in the portal's order (its ':'-prefixed system fields are
    not data). Raises when a column the cleaner reads is gone."""
    columns = [c["fieldName"] for c in view.get("columns", []) if not c["fieldName"].startswith(":")]
    missing = [column for column in REQUIRED if column not in columns]
    if missing:
        raise RuntimeError(f"the Nova Scotia table is missing column(s) {', '.join(missing)} "
                           f"(it has: {', '.join(columns)})")
    return columns


def fetch_rows():
    """Every row, paged in a fixed order, checked against the portal's own count."""
    url = f"{PORTAL}/resource/{DATASET}.json"
    rows = []
    while True:
        page = web.get_json(url, fields={"$limit": PAGE, "$offset": len(rows), "$order": ":id"})
        rows.extend(page)
        if len(page) < PAGE:
            break
    expected = int(web.get_json(url, fields={"$select": "count(*) as n"})[0]["n"])
    if len(rows) != expected:
        raise RuntimeError(f"read {len(rows)} rows but the portal counts {expected}")
    return rows


def tidy(columns, records):
    """The records as sorted tuples in column order; a field the portal leaves out is empty."""
    return sorted(tuple("" if record.get(column) is None else str(record[column]) for column in columns)
                  for record in records)


def data_until(columns, rows):
    """First day of the newest month with an all-substances total."""
    month_at, drug_at = columns.index("year_month"), columns.index("drug_type")
    months = [row[month_at][:10] for row in rows if row[drug_at] == TOTAL_DRUG_TYPE and row[month_at]]
    if not months:
        raise RuntimeError(f"no monthly rows for '{TOTAL_DRUG_TYPE}': the file cannot be dated")
    return datetime.date.fromisoformat(max(months))


def scrape(ctx):
    view = web.get_json(f"{PORTAL}/api/views/{DATASET}.json")
    scraped_on = rows_updated(view)
    if ctx.active and ctx.active.scraped_on and scraped_on <= ctx.active.scraped_on:
        return ScrapeResult.no_new_data(
            f"Nova Scotia table last updated {scraped_on}, active version {ctx.active.scraped_on}")
    columns = columns_of(view)
    rows = tidy(columns, fetch_rows())
    if not rows:
        raise RuntimeError("the Nova Scotia table returned no rows")
    until = data_until(columns, rows)
    path = os.path.join(ctx.work_dir, f"{scraped_on:%Y%m%d}_{until:%Y%m%d}_{KEY}.csv")
    with open(path, "w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle, lineterminator="\n")
        writer.writerow(columns)
        writer.writerows(rows)
    return ScrapeResult.new_data(path, until, scraped_on)


# Manual run: python -m data_scraping.sources.nsRatesFatalities  (writes into ./output)
if __name__ == "__main__":
    from data_scraping.context import ScrapeContext
    print(scrape(ScrapeContext(os.path.join(os.getcwd(), "output"), None, None)))
