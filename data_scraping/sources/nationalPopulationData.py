# Statistics Canada population estimates, July 1 of each year, by province and territory
# (table 17-10-0005-01, read through the Web Data Service). The cleaners use it as the denominator
# for the rates they compute themselves.
#
# The file is the source's own CSV cut down to what is read: 2007 on, all ages, all genders -- one
# row per place per year, every source column kept, cells written exactly as StatCan wrote them.
# It is rebuilt whole on every new release, because StatCan revises the recent years each time.
#
# Change check: one metadata request per run. The table is downloaded only when its release date
# is later than the version we already hold (`scraped_on` is StatCan's release date).
#
# No Selenium: plain HTTP, so this module imports on the web image.

# Python Standard Library Imports
import csv
import datetime
import io
import os
import zipfile

# Internal Dependency Imports
from data_scraping.context import ScrapeResult
from data_scraping.scraping_utilities import web

KEY = "nationalPopulationData"
PRODUCT_ID = 17100005
API = "https://www150.statcan.gc.ca/t1/wds/rest"
FIRST_YEAR = 2007
GENDER, AGE_GROUP = "Total - gender", "All ages"
_NEEDED = ("REF_DATE", "GEO", "Gender", "Age group", "VALUE")


def release_date(metadata):
    """The date StatCan last released the table. Raises when the answer has none: a change check
    that read "unchanged" would skip the source forever."""
    try:
        stamp = metadata[0]["object"]["releaseTime"]
        return datetime.datetime.fromisoformat(stamp).date()
    except (KeyError, IndexError, TypeError, ValueError):
        raise RuntimeError(f"StatCan metadata has no usable release time: {str(metadata)[:200]}")


def select_rows(lines):
    """(header, rows) for the rows the cleaners read, from the full table's CSV lines. Cells stay
    text, exactly as published. Raises when the table no longer has the columns we filter on."""
    reader = csv.reader(lines)
    header = next(reader, None) or []
    header[0] = header[0].lstrip("﻿")
    missing = [column for column in _NEEDED if column not in header]
    if missing:
        raise RuntimeError(f"the population table is missing column(s) {', '.join(missing)} "
                           f"(it has: {', '.join(header)})")
    year_at, gender_at, age_at = (header.index(c) for c in ("REF_DATE", "Gender", "Age group"))
    rows = [row for row in reader
            if row and row[gender_at] == GENDER and row[age_at] == AGE_GROUP
            and row[year_at][:4].isdigit() and int(row[year_at][:4]) >= FIRST_YEAR]
    return header, sorted(rows)   # by year, then place: the same data is always the same bytes


def problems(header, rows):
    """What would make the file unusable: no rows, a place counted twice in a year, or a year
    that not every place has."""
    if not rows:
        return ["no all-ages, all-genders rows from %d on" % FIRST_YEAR]
    year_at, geo_at = header.index("REF_DATE"), header.index("GEO")
    found, seen = [], set()
    for row in rows:
        key = (row[year_at], row[geo_at])
        if key in seen:
            found.append(f"{row[geo_at]} appears twice in {row[year_at]}")
        seen.add(key)
    places = {geo for _, geo in seen}
    for year in sorted({year for year, _ in seen}):
        absent = sorted(places - {geo for y, geo in seen if y == year})
        if absent:
            found.append(f"{year} has no row for {', '.join(absent)}")
    return found


def scrape(ctx):
    scraped_on = release_date(web.post_json(f"{API}/getCubeMetadata", [{"productId": PRODUCT_ID}]))
    if ctx.active and ctx.active.scraped_on and scraped_on <= ctx.active.scraped_on:
        return ScrapeResult.no_new_data(
            f"StatCan released the table on {scraped_on}, active version {ctx.active.scraped_on}")
    link = web.get_json(f"{API}/getFullTableDownloadCSV/{PRODUCT_ID}/en")
    if link.get("status") != "SUCCESS" or not link.get("object"):
        raise RuntimeError(f"StatCan did not return a download link: {str(link)[:200]}")
    archive = zipfile.ZipFile(io.BytesIO(web.get(link["object"])))
    member = f"{PRODUCT_ID}.csv"
    if member not in archive.namelist():
        raise RuntimeError(f"no {member} inside the StatCan download (it has: {', '.join(archive.namelist())})")
    with archive.open(member) as raw:
        header, rows = select_rows(io.TextIOWrapper(raw, encoding="utf-8-sig", newline=""))
    found = problems(header, rows)
    if found:
        raise RuntimeError("population table refused: " + "; ".join(found[:10]))
    # Estimates are for July 1 of the reference year.
    year_at = header.index("REF_DATE")
    data_until = datetime.date(max(int(row[year_at][:4]) for row in rows), 7, 1)
    path = os.path.join(ctx.work_dir, f"{scraped_on:%Y%m%d}_{data_until:%Y%m%d}_{KEY}.csv")
    with open(path, "w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle, lineterminator="\n")
        writer.writerow(header)
        writer.writerows(rows)
    return ScrapeResult.new_data(path, data_until, scraped_on)


# Manual run: python -m data_scraping.sources.nationalPopulationData  (writes into ./output)
if __name__ == "__main__":
    from data_scraping.context import ScrapeContext
    print(scrape(ScrapeContext(os.path.join(os.getcwd(), "output"), None, None)))
