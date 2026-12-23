"""One-off: seed the BC Coroners monthly history from the dashboard's line charts.

The dashboard's monthly tables only show a rolling 13 months, but its line charts go back much
further. This script reads those charts once and writes the committed seed workbook that
bcCoronersReport.scrape() layers under every scrape (bcCoronersReport.accumulate_history), so the
published workbook carries every month back to the start of the charts. Quarters and years need no
seed (the yearly tables already cover every year; quarters are derived from months by the cleaner).
The HSDA monthly tables are not seeded -- their history accumulates from the 13-month window only.

What it does (in a VISIBLE browser, so a Power BI change is observable while it runs):
  1. Loads the dashboard and walks to the BC page (its month x year grid, "Unregulated Drug Deaths by
     Month" -- "Table 1" of the scraped workbook -- is the cross-check reference), the age page
     (Monthly toggle) and the HA monthly page.
  2. For each line chart on the age and HA monthly pages: right-click -> "Export data" when the menu
     offers it (a long, summarised export), otherwise "Show as a table" and scroll the virtualised
     `interactive-grid` until 3 consecutive scrolls add no row, then "Back to report".
  3. Pivots each chart to the scraper's wide monthly layout -- the exact table titles and row-label
     headers of the 13-month tables (HA_Name / Age Group), "YYYY Mon" columns in order. The age
     DEATHS chart has no "Total" series but its 13-month table has a "Total" row, so that row is
     DERIVED as the month-by-month sum of the seeded age series (blank = 0, which is how the
     dashboard shows a zero -- the real 13-month table's Total equals that sum), and only when the
     seed has every other row of the 13-month table (a partial sum would be wrong, not missing).
     Then it checks:
       * the "British Columbia" row of the HA deaths table, and the age "Total" row (charted or
         derived), equal Table 1 for every month they share; a month missing inside the seed's span
         counts as a mismatch -- that is what a skipped grid row looks like;
       * EVERY seeded row equals the reference 13-month table on the months they share -- counts
         exactly, rates within +-RATE_TOLERANCE (display rounding) -- so a wrong-unit series (e.g. a
         chart showing annualised rates where the table shows per-month ones) is refused instead of
         being merged forward for good;
       * no month is missing inside any table's span;
       * all four tables were read, each with rows and months;
       * each table's rows are exactly the rows of the matching current 13-month table: a chart-only
         series would be appended as a separate row instead of lining up (drop it with --drop-series),
         and a series the seed lacks would leave that row's history silently missing (unless named
         with --allow-missing);
       * each table reaches the current 13-month window (no gap between seed and live tables).
     Any problem: the problems are printed and NOTHING is written (exit status 1).
  4. Otherwise writes the seed with bcCoronersReport.write_workbook (same positional "Table N" sheet
     layout as a scrape) and prints where it wrote it.

How to run it (by hand, once; on a machine with a display, Chromium and chromedriver on PATH --
data_scraping/scraping_utilities/driver.py -- and the scraper requirements installed), from the
repository root:

    python -m data_scraping.sources.bc_coroners_history_seed [--active path/to/current_workbook.xlsx]
        [--out PATH] [--drop-series "<table title>=<row label>" ...]
        [--allow-missing "<table title>=<row label>" ...]

  --active       the NEWEST scraped BC Coroners workbook (output/<scraped>_<until>_bcCoronersReport.xlsx)
                 -- Coroners revises recent months, so an older workbook's Table 1 will disagree with
                 today's charts and the cross-check will (rightly) refuse. Or omit it: Table 1 and the
                 13-month tables are then read live from the dashboard during the same walk.
  --out          where to write (default: bcCoronersReport.SEED_PATH,
                 data_scraping/seeds/bcCoronersReport_monthly_history.xlsx).
  --drop-series  drop one chart-only series from one seeded table (repeatable). Use it when a run is
                 refused with "rows not in the current 13-month table": e.g. the age RATES 13-month
                 table has rows 0-18 .. 70-79 only, so an "80+" series on the age rates chart needs
                     --drop-series "Age-Specific Unregulated Drug Death Rates per 100,000=80+"
                 A drop that matches no row is an error.
  --allow-missing  accept that one row of the current 13-month table has no seeded history (repeatable),
                 e.g. a series the chart does not plot. That row's history then simply starts at the
                 live 13-month window (the merge gives it blanks before). Use it only for a row that is
                 genuinely not charted -- a series lost to the grid's column virtualisation should be
                 re-read instead. Naming a row the 13-month table does not have is an error. An age
                 "Total" is derived (above) whenever every age row is seeded; if one is allowed missing,
                 "Total" cannot be derived and must be allowed missing too.

Then commit the resulting file at SEED_PATH (output/ is gitignored; the seed is not). Re-running
later is harmless -- the scraper's merge lets every published version win over the seed.
"""
# Python Standard Library Imports
import argparse
import os
import re
import tempfile
import time

# External Dependency Imports
import pandas

# Internal Dependency Imports
from data_scraping.sources import bcCoronersReport as bcc

# Selenium and bs4 are imported lazily inside the browser functions: the pure parts of this module are
# unit-tested in the test image, which has neither.

BLANK = "\xa0"                                  # how the dashboard renders an empty cell
BY_MONTH_TITLE = "Unregulated Drug Deaths by Month"
BC_ROW = "British Columbia"
TOTAL_ROW = "Total"

# (dashboard page, chart kind) -> (exact table title, row-label header) of the 13-month table it seeds.
# The titles are the scraper's constants (one spelling for scraper, contract and seed).
SEED_TABLES = {
    ("ha", "counts"): (bcc.HA_COUNTS_TITLE, "HA_Name"),
    ("ha", "rates"): (bcc.HA_RATES_TITLE, "HA_Name"),
    ("age", "counts"): (bcc.AGE_COUNTS_TITLE, "Age Group"),
    ("age", "rates"): (bcc.AGE_RATES_TITLE, "Age Group"),
}
HA_COUNTS_TITLE = bcc.HA_COUNTS_TITLE
AGE_COUNTS_TITLE = bcc.AGE_COUNTS_TITLE
RATE_TITLES = frozenset(title for (_, kind), (title, _) in SEED_TABLES.items() if kind == "rates")
RATE_TOLERANCE = 0.05     # a seeded rate may differ from the 13-month table's by display rounding only
# The live tables each visited page must show (asserted before its charts are read).
PAGE_TABLES = {
    "bc": [BY_MONTH_TITLE],
    "age": [SEED_TABLES[("age", "counts")][0], SEED_TABLES[("age", "rates")][0]],
    "ha": [SEED_TABLES[("ha", "counts")][0], SEED_TABLES[("ha", "rates")][0]],
}

SCROLL_PATIENCE = 3       # stop scrolling the grid after this many consecutive scrolls add no row
MAX_SCROLLS = 400         # hard bound on one grid; hitting it is an error, not a silent truncation
SCROLL_PAUSE = 0.6        # seconds for the virtualised grid to render the rows scrolled into view

_RATES = re.compile(r"\brates?\b", re.IGNORECASE)
_TOKENS = re.compile(r"[A-Za-z]+|\d+")
_YEAR = re.compile(r"\d{4}")


#######################################################################################
#                                  Pure helpers                                       #
#######################################################################################

def seed_table_for(page, chart_title):
    """(title, row-label header) of the 13-month table a chart on `page` ("ha" / "age") seeds; the
    chart is a rates chart when its title says "rate(s)", else a counts chart."""
    kind = "rates" if _RATES.search(bcc._clean(chart_title)) else "counts"
    try:
        return SEED_TABLES[(page, kind)]
    except KeyError:
        raise ValueError(f"unknown dashboard page {page!r} (expected one of 'ha', 'age')") from None


def _cell_text(value):
    """A cell as the dashboard would show it: blanks -> BLANK, whole floats without ".0"."""
    if value is None or (not isinstance(value, str) and pandas.isna(value)):
        return BLANK
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value)


def _is_total(label):
    return bcc._clean(label).lower().startswith("total")


def _parse_label(label):
    """(year or None, month or None) from a grid/export row label: "2024, May", "May 2024",
    "2024-05", "2024-05-01 00:00:00", a bare year group row "2024", a bare month row "May".
    ValueError for a word that is not a month or a numeric month outside 1-12."""
    year = month = None
    for token in _TOKENS.findall(bcc._clean(label)):
        if not token.isdigit():
            month = bcc._month_number(token)
        elif len(token) == 4 and year is None:
            year = int(token)
        elif year is not None and month is None and len(token) <= 2:      # ISO "2024-05[-01]"
            month = int(token)
            if not 1 <= month <= 12:
                raise ValueError(f"not a month: {token!r} in {label!r}")
    return year, month


def grid_records(header, rows):
    """A "Show as a table" grid -> [(year, month, series, value)].

    header: [corner, *series] column headers; rows: [label, *values], one per period. Handles both
    layouts Power BI uses: one row per month ("2024, May") and a year group row ("2024", blank cells)
    followed by bare month rows ("May"). Total rows are skipped; values are kept as displayed."""
    series = [bcc._clean(h) for h in header[1:]]
    records = []
    year = None
    for row in rows:
        label, values = row[0], list(row[1:])
        if len(values) != len(series):
            raise ValueError(f"row {label!r} has {len(values)} values for {len(series)} series {series}")
        if _is_total(label):
            continue
        row_year, month = _parse_label(label)
        if row_year is not None:
            year = row_year
        if month is None:
            if row_year is None:
                raise ValueError(f"no period in row label {label!r}")
            continue                                            # a year group row
        if year is None:
            raise ValueError(f"month row {label!r} has no year (no year row above it)")
        records.extend((year, month, name, value) for name, value in zip(series, values))
    return records


def export_records(frame):
    """A long "Export data" (summarised) frame -> [(year, month, series, value)]: the period in the
    leading column(s) (e.g. Year + Month), then the legend (series) column, then the value."""
    frame = frame.dropna(how="all")
    if frame.shape[1] < 3:
        raise ValueError(f"an exported chart needs period, series and value columns; got {list(frame.columns)}")
    records = []
    for row in frame.itertuples(index=False):
        *parts, series, value = row
        label = " ".join(_cell_text(part) for part in parts if _cell_text(part) != BLANK)
        year, month = _parse_label(label)
        if year is None or month is None:
            raise ValueError(f"exported row has no full year + month period: {label!r}")
        records.append((year, month, bcc._clean(series), _cell_text(value)))
    return records


def pivot_monthly(records, row_label, row_order=()):
    """[(year, month, series, value)] -> the wide monthly frame [row_label, "YYYY Mon"...] with month
    columns in chronological order and one row per series: `row_order` first (labels it lacks are
    skipped), then any other series in first-seen order. A period a series lacks is BLANK; the same
    (series, month) twice with different values is a ValueError."""
    cells = {}
    series_seen = []
    for year, month, series, value in records:
        series = bcc._clean(series)
        key = (series, (year, month))
        if key in cells and cells[key] != value:
            raise ValueError(f"{series} {bcc._month_header(year, month)} read twice with different values: "
                             f"{cells[key]!r} vs {value!r}")
        cells[key] = value
        if series not in series_seen:
            series_seen.append(series)
    periods = sorted({period for _, period in cells})
    order = [bcc._clean(label) for label in row_order]
    rows = [s for s in order if s in series_seen] + [s for s in series_seen if s not in order]
    data = [[s, *(cells.get((s, p), BLANK) for p in periods)] for s in rows]
    return pandas.DataFrame(data, columns=[row_label, *(bcc._month_header(*p) for p in periods)], dtype=object)


def snapshot_rows(raw_rows):
    """The browser's row dicts ({"index": aria-rowindex or None, "headers": [rowheader texts],
    "cells": [gridcell texts]}) -> [(key, [label, *cells])]. The key is the row's aria-rowindex when
    Power BI sets one (stable across scrolls, unique even for repeated "May" rows), else the label
    (the row-header texts joined). Rows with neither headers nor cells (the column-header row) are
    dropped."""
    out = []
    for row in raw_rows:
        headers = [bcc._clean(h) for h in row.get("headers") or []]
        cells = list(row.get("cells") or [])
        if not headers and not cells:
            continue
        label = " ".join(h for h in headers if h)
        index = row.get("index")
        out.append((int(index) if index not in (None, "") else label, [label, *cells]))
    return out


def accumulate_rows(snapshots, patience=SCROLL_PATIENCE):
    """Merge successive snapshots of a virtualised grid ([(key, cells)] each -- the first before any
    scroll, then one per scroll) into its full row list. Stops reading as soon as `patience`
    consecutive snapshots add no new key. Rows come back ordered by key when every key is an
    aria-rowindex (int), else in first-seen order. A key seen again with different cells means the
    key is not unique (ValueError); running out of snapshots before settling is a RuntimeError."""
    rows = {}
    unchanged = 0
    for snapshot in snapshots:
        added = False
        for key, cells in snapshot:
            cells = list(cells)
            if key not in rows:
                rows[key] = cells
                added = True
            elif rows[key] != cells:
                raise ValueError(f"grid row {key!r} read twice with different cells: {rows[key]} vs {cells}")
        unchanged = 0 if added else unchanged + 1
        if unchanged >= patience:
            keys = list(rows)
            if keys and all(isinstance(k, int) for k in keys):
                keys.sort()
            return [rows[k] for k in keys]
    raise RuntimeError(f"the grid was still producing new rows when the scroll limit was reached "
                       f"({len(rows)} rows read); raise MAX_SCROLLS or check the scrolling")


def _number(value):
    """A cell for comparison: None for blank, a float when numeric ("1,234", "7.0", 3.5), else text."""
    if value is None or (not isinstance(value, str) and pandas.isna(value)):
        return None
    text = bcc._clean(value).replace(",", "")
    if not text:
        return None
    try:
        return float(text.rstrip("%"))
    except ValueError:
        return text


def _month_index(period):
    year, month = period
    return year * 12 + month


def _row_values(frame, row):
    """{(year, month): value} for the first row of a monthly frame labelled `row`, None if none is."""
    for values in frame.itertuples(index=False):
        if bcc._clean(values[0]) == row:
            return {bcc.period_sort_key(c): v for c, v in zip(frame.columns[1:], values[1:])}
    return None


def _by_month_values(by_month):
    """{(year, month): value} from the Table 1 grid (month-name rows x year columns; the Total row and
    any non-year column are ignored)."""
    years = {col: int(bcc._clean(col)) for col in by_month.columns[1:] if _YEAR.fullmatch(bcc._clean(col))}
    out = {}
    for row in by_month.itertuples(index=False):
        try:
            month = bcc._month_number(row[0])
        except ValueError:
            continue
        for col, value in zip(by_month.columns[1:], row[1:]):
            if col in years:
                out[(years[col], month)] = value
    return out


def cross_check(frame, by_month, row=BC_ROW):
    """Mismatches (strings; empty = pass) between row `row` of a seeded monthly frame and the Table 1
    month x year grid, for every Table 1 month inside the seed's first..last month. A month the seed
    lacks inside that span is a mismatch (a skipped grid row), as is no overlap at all."""
    seed_values = _row_values(frame, row)
    if not seed_values:
        return [f"no {row!r} row (with months) to check against {BY_MONTH_TITLE!r}"]
    table1 = _by_month_values(by_month)
    first, last = min(seed_values), max(seed_values)
    overlap = sorted(key for key in table1 if first <= key <= last)
    if not overlap:
        return [f"{row!r}: no month of the seed ({bcc._month_header(*first)}..{bcc._month_header(*last)}) "
                f"overlaps {BY_MONTH_TITLE!r}"]
    problems = []
    for key in overlap:
        if _number(seed_values.get(key)) == _number(table1[key]):
            continue
        label = bcc._month_header(*key)
        if key not in seed_values:
            problems.append(f"{row!r} {label}: missing from the seed; {BY_MONTH_TITLE!r} has {table1[key]!r}")
        else:
            problems.append(f"{row!r} {label}: seed {seed_values[key]!r} vs {BY_MONTH_TITLE!r} {table1[key]!r}")
    return problems


def month_gaps(frame):
    """ "YYYY Mon" headers missing between a monthly frame's first and last month column."""
    present = {bcc.period_sort_key(c) for c in frame.columns[1:]}
    if not present:
        return []
    gaps = []
    year, month = min(present)
    last = max(present)
    while (year, month) < last:
        if (year, month) not in present:
            gaps.append(bcc._month_header(year, month))
        year, month = (year + 1, 1) if month == 12 else (year, month + 1)
    return gaps


def _sum_text(values):
    """The displayed sum of count cells (blank = 0, the dashboard's zero), None if one is not a number."""
    total = 0.0
    for value in values:
        number = _number(value)
        if isinstance(number, str):
            return None
        total += number or 0.0
    return _cell_text(total)


def derive_age_total(tables, reference):
    """Add the age deaths table's "Total" row as the month-by-month sum of its seeded age series when
    the reference 13-month table has a "Total" row the seed lacks (the age chart plots the age groups
    only) and the seed has every other reference row -- a sum missing a series would be wrong, so then
    nothing is derived and the missing "Total" is reported by validate_seed. A month where a cell is
    not a number gets a BLANK total (the Table 1 cross-check then refuses it). Returns new tables."""
    known = reference.get((AGE_COUNTS_TITLE, "month"))
    out = []
    for title, frame in tables:
        if title == AGE_COUNTS_TITLE and known is not None and len(frame.columns) > 1:
            labels = [bcc._clean(v) for v in frame.iloc[:, 0]]
            expected = [bcc._clean(v) for v in known.iloc[:, 0]]
            parts = [label for label in expected if label != TOTAL_ROW]
            if TOTAL_ROW in expected and TOTAL_ROW not in labels and parts and all(p in labels for p in parts):
                rows = frame[frame.iloc[:, 0].map(bcc._clean).isin(parts)]
                totals = [_sum_text(rows[column]) or BLANK for column in frame.columns[1:]]
                total_row = pandas.DataFrame([[TOTAL_ROW, *totals]], columns=frame.columns, dtype=object)
                frame = pandas.concat([frame, total_row], ignore_index=True)
        out.append((title, frame))
    return out


def _same(seed_value, live_value, tolerance):
    a, b = _number(seed_value), _number(live_value)
    if isinstance(a, float) and isinstance(b, float):
        return abs(a - b) <= tolerance + 1e-9
    return a == b


def reference_mismatches(title, frame, known):
    """Mismatches (strings; empty = pass) between every seeded row and the same row of the reference
    13-month table, on the months both have: counts exactly, rates within RATE_TOLERANCE."""
    tolerance = RATE_TOLERANCE if title in RATE_TITLES else 0.0
    live_columns = {bcc.period_sort_key(c): c for c in known.columns[1:]}
    seed_columns = {bcc.period_sort_key(c): c for c in frame.columns[1:]}
    shared = sorted(set(live_columns) & set(seed_columns))
    live_rows = {}
    for row in known.itertuples(index=False):
        live_rows.setdefault(bcc._clean(row[0]), dict(zip(known.columns[1:], row[1:])))
    problems = []
    for row in frame.itertuples(index=False):
        label = bcc._clean(row[0])
        live = live_rows.get(label)
        if live is None:
            continue                       # reported as "rows not in the current 13-month table"
        seeded = dict(zip(frame.columns[1:], row[1:]))
        for key in shared:
            seed_value, live_value = seeded[seed_columns[key]], live[live_columns[key]]
            if not _same(seed_value, live_value, tolerance):
                problems.append(f"{label!r} {bcc._month_header(*key)}: seed {seed_value!r} vs 13-month table "
                                f"{live_value!r}")
    return problems


def build_seed(charts, reference):
    """[(page, chart title, records)] -> [(table title, wide monthly frame)], rows in the order of the
    reference's 13-month table of the same title. Two charts mapping to one table is a ValueError."""
    tables = []
    sources = {}
    for page, chart_title, records in charts:
        title, row_label = seed_table_for(page, chart_title)
        if title in sources:
            raise ValueError(f"charts {sources[title]!r} and {chart_title!r} both map to {title!r}")
        sources[title] = chart_title
        known = reference.get((title, "month"))
        order = known.iloc[:, 0].tolist() if known is not None else ()
        tables.append((title, pivot_monthly(records, row_label, order)))
    return tables


def validate_seed(tables, reference, allow_missing=()):
    """Every reason not to write the seed (strings; empty = write it). `reference` is read_tables()
    of a current workbook (or the same tables read live): its Table 1 and 13-month tables. All four
    SEED_TABLES must be present with rows and months, carry exactly the rows of the matching
    13-month table (except the (title, label) rows in `allow_missing`), and agree with it on every
    shared month -- a partial or wrong seed would be committed and merged forward for good."""
    problems = []
    by_title = dict(tables)
    allowed = set(allow_missing)
    for title, label in sorted(allowed):
        known = reference.get((title, "month"))
        if known is not None and label not in {bcc._clean(v) for v in known.iloc[:, 0]}:
            problems.append(f"--allow-missing {title}={label}: the current 13-month table has no row {label!r}")
    for title, _ in SEED_TABLES.values():
        if title not in by_title:
            problems.append(f"{title!r}: no chart was read for this table (check LINE_CHART_XPATH and the "
                            f"chart titles)")
    for title, frame in tables:
        if frame.empty or len(frame.columns) < 2:
            problems.append(f"{title!r}: the chart produced no rows or no months ({len(frame)} rows, "
                            f"{len(frame.columns) - 1} months)")
            continue
        gaps = month_gaps(frame)
        if gaps:
            problems.append(f"{title!r}: months missing inside its span: {', '.join(gaps)}")
        known = reference.get((title, "month"))
        if known is None:
            problems.append(f"{title!r}: the reference has no 13-month table to line the rows up with")
            continue
        labels = [bcc._clean(v) for v in known.iloc[:, 0]]
        seeded = [bcc._clean(v) for v in frame.iloc[:, 0]]
        unknown = [r for r in seeded if r not in labels]
        if unknown:
            problems.append(f"{title!r}: rows not in the current 13-month table, so their history would "
                            f"not line up: {unknown} (drop a chart-only series with --drop-series)")
        missing = [r for r in labels if r not in seeded and (title, r) not in allowed]
        if missing:
            problems.append(f"{title!r}: rows of the current 13-month table the seed lacks (a series the chart "
                            f"did not show, or one lost to column virtualisation): {missing}")
        if len(known.columns) > 1:
            seed_last = max(bcc.period_sort_key(c) for c in frame.columns[1:])
            live_first = min(bcc.period_sort_key(c) for c in known.columns[1:])
            if _month_index(seed_last) + 1 < _month_index(live_first):
                problems.append(f"{title!r}: the seed ends at {bcc._month_header(*seed_last)} but the current "
                                f"table starts at {bcc._month_header(*live_first)} -- the history would have a "
                                f"gap (did the grid scroll stop early?)")
            mismatches = reference_mismatches(title, frame, known)
            if mismatches:
                kind = f"rates (+-{RATE_TOLERANCE})" if title in RATE_TITLES else "counts (exact)"
                problems.append(f"{title!r}: {len(mismatches)} value(s) differ from the current 13-month table "
                                f"on shared months, compared as {kind} -- wrong unit or a misread series? e.g. "
                                f"{'; '.join(mismatches[:5])}")

    by_month = reference.get((BY_MONTH_TITLE, "year"))
    if by_month is None:
        problems.append(f"the reference has no {BY_MONTH_TITLE!r} table to cross-check against")
        return problems
    ha = by_title.get(HA_COUNTS_TITLE)
    if ha is not None and not ha.empty:
        problems += [f"{HA_COUNTS_TITLE!r}: {p}" for p in cross_check(ha, by_month)]
    age = by_title.get(AGE_COUNTS_TITLE)
    if age is not None and TOTAL_ROW in {bcc._clean(v) for v in age.iloc[:, 0]}:
        problems += [f"{AGE_COUNTS_TITLE!r}: {p}" for p in cross_check(age, by_month, TOTAL_ROW)]
    return problems


def parse_drop_series(text, flag="--drop-series"):
    """ "<table title>=<row label>" (a --drop-series / --allow-missing value) -> (title, label); the
    title must be one of the seeded tables."""
    title, sep, label = text.partition("=")
    title, label = bcc._clean(title), bcc._clean(label)
    seed_titles = [t for t, _ in SEED_TABLES.values()]
    if not sep or not label:
        raise ValueError(f"{flag} wants '<table title>=<row label>', got {text!r}")
    if title not in seed_titles:
        raise ValueError(f"{flag}: {title!r} is not a seeded table; one of {seed_titles}")
    return title, label


def drop_series(tables, drops):
    """Remove the (title, label) rows in `drops` from the seed tables. A drop that matches no row is a
    ValueError (a typo would otherwise do nothing and the run would be refused for the wrong reason)."""
    out = []
    unused = set(drops)
    for title, frame in tables:
        labels = frame.iloc[:, 0].map(bcc._clean)
        doomed = {label for t, label in drops if t == title}
        unused -= {(title, label) for label in doomed if label in set(labels)}
        out.append((title, frame[~labels.isin(doomed)].reset_index(drop=True)))
    if unused:
        raise ValueError(f"--drop-series matched no seeded row: {sorted(unused)}")
    return out


def check_page(page, titles):
    """Fail fast when the live tables read on a page are not the ones expected there (the dashboard's
    page order changed): every expected title must be among `titles`."""
    expected = PAGE_TABLES[page]
    seen = {bcc._clean(t) for t in titles}
    missing = [t for t in expected if t not in seen]
    if missing:
        raise RuntimeError(f"the {page} page does not show {missing} (it shows {sorted(seen)}); "
                           f"the dashboard's page order or titles changed")


def write_seed(path, tables):
    """Write the seed tables in the scraper's workbook layout (creating the directory)."""
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    bcc.write_workbook(path, tables)


#######################################################################################
#                         Browser walk (run by hand, visible)                         #
#######################################################################################

LINE_CHART_XPATH = "//div[contains(@class, 'visual-lineChart')]"
EXPORT_DATA_XPATH = "//button[@aria-description='Export data' or normalize-space(.)='Export data']"
EXPORT_CONFIRM_XPATH = "//button[normalize-space(.)='Export']"
VISUAL_TITLE_XPATH = ("./ancestor::div[contains(@class, 'visualWrapper') or contains(@class, 'visualContainer')][1]"
                      "//div[contains(@class, 'visualTitleArea')]")
EXPORT_TIMEOUT = 120      # seconds for an "Export data" download to land

# One read of the grid's rendered rows, done in the page so a Power BI re-render between Selenium
# calls cannot leave us holding stale elements. textContent keeps the dashboard's NBSP blanks,
# matching the regular scraper's bs4 `.text`.
_SNAPSHOT_JS = """
const grid = arguments[0];
const rows = Array.from(grid.querySelectorAll('[role="row"]'));
const headerRow = rows.find(r => r.querySelector('[role="columnheader"]'));
const texts = (el, role) => Array.from(el.querySelectorAll(`[role="${role}"]`), c => c.textContent);
return {
  header: headerRow ? texts(headerRow, 'columnheader') : [],
  rows: rows.filter(r => r !== headerRow).map(r => ({
    index: r.getAttribute('aria-rowindex'),
    headers: texts(r, 'rowheader'),
    cells: texts(r, 'gridcell'),
  })),
};
"""

# Scroll the grid's own scrolling viewport (the first descendant that overflows vertically) by most of
# a screen; returns false when no such viewport exists. Every seeded chart spans years of months, so
# its grid always overflows -- false means the selector no longer finds Power BI's viewport.
_SCROLL_JS = """
const grid = arguments[0];
const nodes = [grid, ...grid.querySelectorAll('*')];
const viewport = nodes.find(n => n.scrollHeight > n.clientHeight + 1
                                 && /(auto|scroll)/.test(getComputedStyle(n).overflowY));
if (!viewport) return false;
viewport.scrollTop += Math.max(viewport.clientHeight * 0.8, 40);
return true;
"""


def collect_from_dashboard(download_dir):
    """Walk the dashboard in a visible browser -> (charts, live_reference).

    charts: [(page, chart title, records)] for every line chart on the age page (Monthly toggle on)
    and the HA monthly page. live_reference: Table 1 and the 13-month tables of those pages, keyed and
    cleaned exactly like read_tables() of a workbook (used when --active is not given)."""
    from selenium.webdriver.common.by import By
    from selenium.webdriver.support import expected_conditions
    from selenium.webdriver.support.ui import WebDriverWait

    from data_scraping.scraping_utilities.driver import start_driver

    def next_page(times=1):
        for _ in range(times):
            WebDriverWait(driver, 15).until(expected_conditions.element_to_be_clickable(
                (By.XPATH, bcc.NEXT_PAGE_XPATH))).click()
            time.sleep(3)   # let the page render before looking for its visuals

    driver = start_driver(headless=False, download_dir=download_dir)
    try:
        scraped_on, data_until = bcc._dashboard_dates(driver)       # loads DASHBOARD_URL
        print(f"Dashboard refreshed {scraped_on}, data up to {data_until:%Y-%m}")
        live = []
        charts = []

        # Page 1 -- BC: its only grid is Table 1, the month x year grid of BC totals.
        next_page()
        bc_tables = _read_grids(driver, data_until, monthly=False)
        check_page("bc", [title for title, _ in bc_tables])
        live += bc_tables[:1]

        # Page 2 -- Age group: switch to Monthly, read the 13-month tables, then every line chart.
        next_page()
        WebDriverWait(driver, 15).until(expected_conditions.presence_of_element_located(
            (By.XPATH, bcc.MONTHLY_TOGGLE_XPATH))).click()
        time.sleep(3)
        age_tables = _read_grids(driver, data_until, monthly=True)
        check_page("age", [title for title, _ in age_tables])
        live += age_tables
        charts += _read_line_charts(driver, download_dir, "age")

        # Pages 3 (sex) and 4 (HA by year) are not needed; page 5 is the HA monthly page.
        next_page(3)
        ha_tables = _read_grids(driver, data_until, monthly=True)
        check_page("ha", [title for title, _ in ha_tables])
        live += ha_tables
        charts += _read_line_charts(driver, download_dir, "ha")

        # Key the live tables exactly as an --active workbook would be (titles/headers cleaned,
        # (title, grain) keys) by round-tripping them through the scraper's own writer and reader.
        path = os.path.join(download_dir, "live_reference.xlsx")
        bcc.write_workbook(path, live)
        return charts, bcc.read_tables(path)
    finally:
        driver.quit()


def _read_grids(driver, data_until, monthly):
    """The page's matrix tables, parsed by the regular scraper's parser -> [(title, frame)]."""
    import bs4
    from selenium.webdriver.common.by import By
    from selenium.webdriver.support import expected_conditions
    from selenium.webdriver.support.ui import WebDriverWait

    grids = WebDriverWait(driver, 15).until(expected_conditions.presence_of_all_elements_located(
        (By.XPATH, bcc.GRID_XPATH)))
    html = [grid.get_attribute("outerHTML") for grid in grids]
    return [bcc.parse_powerBI_table(bs4.BeautifulSoup(h, "html.parser"),
                                    "monthly" if monthly else None, data_until=data_until) for h in html]


def _read_line_charts(driver, download_dir, page):
    """read_chart() every line chart on the current page -> [(page, title, records)]."""
    from selenium.webdriver.common.by import By
    from selenium.webdriver.support import expected_conditions
    from selenium.webdriver.support.ui import WebDriverWait

    count = len(driver.find_elements(By.XPATH, LINE_CHART_XPATH))
    if not count:
        raise RuntimeError(f"no line charts on the {page} page -- check LINE_CHART_XPATH")
    out = []
    for index in range(count):
        # Re-find every time: the page re-renders after "Back to report", staling earlier elements.
        graph = WebDriverWait(driver, 15).until(expected_conditions.presence_of_all_elements_located(
            (By.XPATH, LINE_CHART_XPATH)))[index]
        title, records = read_chart(driver, graph, download_dir)
        months = {(year, month) for year, month, _, _ in records}
        print(f"  {page} page: {title!r} -> {len(records)} values over {len(months)} months")
        out.append((page, title, records))
    return out


def read_chart(driver, graph, download_dir):
    """One line chart -> (title, records): "Export data" when the right-click menu offers it, else
    "Show as a table" + scrolling the virtualised grid, then "Back to report"."""
    from selenium.common.exceptions import NoSuchElementException
    from selenium.webdriver import ActionChains
    from selenium.webdriver.common.by import By
    from selenium.webdriver.support import expected_conditions
    from selenium.webdriver.support.ui import WebDriverWait

    wait = WebDriverWait(driver, 15)
    try:
        title = graph.find_element(By.XPATH, VISUAL_TITLE_XPATH).text
    except NoSuchElementException:
        title = ""

    ActionChains(driver).context_click(graph).perform()
    show_as_table = wait.until(expected_conditions.presence_of_element_located((By.XPATH, bcc.SHOW_AS_TABLE_XPATH)))
    export = driver.find_elements(By.XPATH, EXPORT_DATA_XPATH)     # the menu is open: is export allowed?
    if export:
        export[0].click()
        return title, export_records(_download_export(driver, download_dir))

    show_as_table.click()
    grids = wait.until(expected_conditions.presence_of_all_elements_located((By.XPATH, bcc.POPOUT_GRID_XPATH)))
    if len(grids) != 1:
        raise RuntimeError(f"expected one grid in the 'Show as a table' view, found {len(grids)}")
    title = wait.until(expected_conditions.presence_of_element_located(
        (By.XPATH, bcc.POPOUT_TITLE_XPATH))).text or title
    header, snapshots = _grid_snapshots(driver, grids[0])
    rows = accumulate_rows(snapshots)
    wait.until(expected_conditions.presence_of_element_located((By.XPATH, bcc.BACK_TO_REPORT_XPATH))).click()
    time.sleep(2)
    return title, grid_records(header, rows)


def _grid_snapshots(driver, grid):
    """(column headers, lazy snapshots): the rendered rows now, then again after each scroll.
    accumulate_rows() decides when to stop pulling."""
    first = driver.execute_script(_SNAPSHOT_JS, grid)

    def snapshots():
        yield snapshot_rows(first["rows"])
        for _ in range(MAX_SCROLLS):
            if not driver.execute_script(_SCROLL_JS, grid):
                raise RuntimeError("no scrollable viewport found in the 'Show as a table' grid; check _SCROLL_JS")
            time.sleep(SCROLL_PAUSE)
            yield snapshot_rows(driver.execute_script(_SNAPSHOT_JS, grid)["rows"])

    return first["header"], snapshots()


def _download_export(driver, download_dir):
    """Confirm the export dialog (its default: summarised data) and read the file it downloads."""
    from selenium.webdriver.common.by import By
    from selenium.webdriver.support import expected_conditions
    from selenium.webdriver.support.ui import WebDriverWait

    before = set(os.listdir(download_dir))
    WebDriverWait(driver, 15).until(expected_conditions.element_to_be_clickable(
        (By.XPATH, EXPORT_CONFIRM_XPATH))).click()
    deadline = time.time() + EXPORT_TIMEOUT
    while time.time() < deadline:
        new = [name for name in set(os.listdir(download_dir)) - before
               if not name.endswith((".crdownload", ".tmp"))]
        if new:
            path = os.path.join(download_dir, new[0])
            if path.lower().endswith(".csv"):
                return pandas.read_csv(path, dtype=object)
            return pandas.read_excel(path, dtype=object)
        time.sleep(1)
    raise RuntimeError(f"the exported file never appeared in {download_dir}")


#######################################################################################
#                                     Entry point                                     #
#######################################################################################

def main(argv=None):
    parser = argparse.ArgumentParser(
        prog="python -m data_scraping.sources.bc_coroners_history_seed",
        description="One-off: seed the BC Coroners monthly history from the dashboard's line charts.")
    parser.add_argument("--active", help="a current scraped bcCoronersReport workbook; its Table 1 and "
                                         "13-month tables are the cross-check reference (default: read live)")
    parser.add_argument("--out", default=bcc.SEED_PATH, help=f"where to write the seed (default: {bcc.SEED_PATH})")
    parser.add_argument("--drop-series", action="append", default=[], metavar="TITLE=LABEL",
                        help="drop a chart-only series from a seeded table, e.g. "
                             "'Age-Specific Unregulated Drug Death Rates per 100,000=80+' (repeatable)")
    parser.add_argument("--allow-missing", action="append", default=[], metavar="TITLE=LABEL",
                        help="accept a 13-month row the seed has no history for; its history starts at "
                             "the live window (repeatable)")
    args = parser.parse_args(argv)
    try:
        drops = [parse_drop_series(text) for text in args.drop_series]
        allowed = [parse_drop_series(text, "--allow-missing") for text in args.allow_missing]
    except ValueError as error:
        parser.error(str(error))

    reference = None
    if args.active:                       # read it before the long browser walk, so a bad path fails fast
        if not os.path.exists(args.active):
            raise FileNotFoundError(args.active)
        reference = bcc.read_tables(args.active)

    with tempfile.TemporaryDirectory(prefix="bcc-history-seed-") as download_dir:
        charts, live_reference = collect_from_dashboard(download_dir)
    if reference is None:
        reference = live_reference

    tables = drop_series(build_seed(charts, reference), drops)
    for title, label in drops:
        print(f"Dropped series {label!r} from {title!r} (--drop-series)")
    before = {title: len(frame) for title, frame in tables}
    tables = derive_age_total(tables, reference)
    if len(dict(tables).get(AGE_COUNTS_TITLE, ())) > before.get(AGE_COUNTS_TITLE, 0):
        print(f"Derived {TOTAL_ROW!r} for {AGE_COUNTS_TITLE!r} as the sum of its age series")
    for title, label in allowed:
        print(f"Allowing {label!r} of {title!r} to have no seeded history (--allow-missing)")
    for title, frame in tables:
        periods = list(frame.columns[1:])
        span = f"{periods[0]} .. {periods[-1]}" if periods else "no months"
        print(f"{title}: {len(frame)} rows, {len(periods)} months ({span})")

    problems = validate_seed(tables, reference, allowed)
    if problems:
        print(f"Seed NOT written -- {len(problems)} problem(s):")
        for problem in problems:
            print(f"  - {problem}")
        return 1

    write_seed(args.out, tables)
    out = os.path.abspath(args.out)
    print(f"Cross-check passed. Wrote the monthly-history seed to {out}")
    if out != os.path.abspath(bcc.SEED_PATH):
        print(f"The scraper reads the seed from {bcc.SEED_PATH}; move it there before committing.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
