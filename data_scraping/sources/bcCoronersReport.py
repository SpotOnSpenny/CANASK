"""BC Coroners Service unregulated-drug-deaths dashboard (Power BI) -> the bcCoronersReport workbook.

!! WARNING -- never Upload a raw BC Coroners workbook through the Data Updates page. !!
The dashboard's monthly tables are a rolling 13-month window; only scrape() merges them onto the
live version's accumulated monthly history (accumulate_history). An Upload (orchestrator
process_upload) skips that merge, so a raw workbook -- an old output/ file, or a manual run
without --history -- would replace years of monthly history with 13 months. Tier 2's history check
(registry._coroners_history_compare -> history_losses, run by checks.tier2 against the live
version) HOLDS such a file: do not publish it, discard it. Recovery if one was published: Roll
back to the previous version on the Data Updates page (it re-activates that version and
rebuilds). If a hand-run file must be uploaded, produce it with
`python -m data_scraping.sources.bcCoronersReport --history <the live version's archived workbook>`
so the merge has run.
"""
# Python Standard Library Imports
import argparse
import datetime
import html.parser
import os
import re
import shutil
import tempfile
import time

# External Dependency Imports
import pandas

# Internal Dependency Imports
from data_scraping.context import ScrapeResult


#######################################################################################
#                                       Notes:                                        #
# PowerBI proved somewhat funky, but after dealing with it for a while, I was able to #
# write out some generalized functions to assist with parsing the data based on the   #
# format that it is presented in. These functions are in this file for now, but if we #
# come across any more PowerBI sources, we can very likely use them to scrape away    #
# whatever data that we choose.                                                       #
#                                                                                     #
# In general, the pattern is to find the table and load it as a BS4 soup for parsing, #
# which then gets converted into a dataframe. The reason for this is because PowerBI  #
# has a funny habit of re-loading elements when it doesn't need to which results in   #
# almost constant stale reference errors in selenium. By saving the HTML and parsing  #
# it with bs4 we can avoid this by saving the HTML to memory as soon as we obtain it. #
# There are also a number of options that can be passed to the function that does this#
# which relate to things like the title and format of the data presented. For instence#
# the monthly data is presented in a way that requires a bit of extra work to get the #
# correct headers, so there's an option for that.                                     #
#                                                                                     #
# There are also some special cases where the data is initiatlly presented on the     #
# page as a visualization with no actual data present. This requires us to use the    #
# Selenium action chain to context click the graph, which then allows us to view the  #
# data as a chart which we can collect. This is all accomplished within the           #
# show_as_table function, which needs the graph element, driver and any additional    #
# title options which the parse_powerBI_table function needs for the table.          #
#                                                                                     #
# For maintainability, there are also comments above each block of code which detail  #
# what page the code is designed to scrape from. If there are any changes to the      #
# number of charts or tables compared to the expected number, the function will warn  #
# you so that you can check the source for any changes. In this case, the function    #
# will attempt to scrape but will likely fail as the rules are on the wrong pages.    #
# If this becomes a consistent problem needing to be fixed, we can always add a bit   #
# that checks for the title of the page and turn the sequential scraping into a match #
# case statement, but for now, we'll leave it as is because it does the job!          #
#######################################################################################
# Selenium and bs4 are imported lazily inside the page-scraping functions -- this module must stay
# importable on the web image (no Selenium/bs4), which reads workbooks through read_tables().
#
# Monthly history: the dashboard's monthly tables are a rolling 13-month window. Each scrape merges
# them onto the previous published version (ctx.fetch_active) -- or, before one exists, the committed
# seed -- so the published workbook accumulates every month ever seen (accumulate_history).
#
# Known, out of scope here: show_as_table() output is truncated at ~20 rows because the popout's
# interactive grid is virtualised. (The Carfentanil/Xylazine/Medetomidine toggle on the Fentanyl
# Detected page does take effect since the report republished in Oct 2026: it gives three different
# sets of tables. Before that the three sets were identical copies of the carfentanil tables.)

# The Coroners Service republishes the dashboard under a NEW Power BI link from time to time (the old
# link then answers "key not found"), so the link is never hard-coded: every scrape starts at their
# statistical reports page and follows the dashboard link it lists (find_dashboard_url).
REPORTS_PAGE_URL = "https://www2.gov.bc.ca/gov/content/life-events/death/coroners-service/statistical-reports"
_POWERBI_VIEW = "https://app.powerbi.com/view"
_DASHBOARD_LINK_TEXT = re.compile(r"unregulated\s+drug", re.IGNORECASE)   # "Unregulated Drug Toxicity Deaths (to ...)"
KEY = "bcCoronersReport"
# The widest window any of the dashboard's monthly tables shows (Oct 2026: the age-specific rates table
# shows 14 months, the other five 13). A month older than this exists only in our own history.
ROLLING_WINDOW_MONTHS = 14
SEED_PATH = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                         "seeds", "bcCoronersReport_monthly_history.xlsx")

# Power BI XPaths shared with the one-off monthly-history seed script (bc_coroners_history_seed).
GRID_XPATH = "//div[@role='grid' and contains(@class, 'interactive-grid')]/ancestor-or-self::div[contains(@class, 'visualWrapper')]"
NEXT_PAGE_XPATH = "//button[@aria-label='Next Page']"
MONTHLY_TOGGLE_XPATH = "//div[contains(text(), 'Monthly')]/ancestor-or-self::visual-modern"
SHOW_AS_TABLE_XPATH = "//button[@aria-description='Show as a table']"
POPOUT_GRID_XPATH = "//div[contains(@class, 'interactive-grid')]"
POPOUT_TITLE_XPATH = "//div[@class='popOutBar']/div[contains(@class, 'title')]"
BACK_TO_REPORT_XPATH = "//button[@aria-label='Back to report']"
# The per-drug charts on the Drugs Detected page. The Carfentanil chart is a column chart; the report
# republished in Oct 2026 draws Xylazine and Medetomidine as clustered column charts. Only the chart
# for the drug toggled on is in the page, so either type is "the" chart.
DRUG_CHART_XPATH = ("//div[contains(@class, ' visual-columnChart') or "
                    "contains(@class, ' visual-clusteredColumnChart')]")

# The dashboard's titles for the tables that carry monthly history -- the single spelling: the
# registry's tier-1 contract and the history seed script (SEED_TABLES) import these.
HA_COUNTS_TITLE = "Unregulated Drug Deaths by Health Authority of Injury"
HA_RATES_TITLE = "Unregulated Drug Death Rates per 100,000 by Health Authority of Injury"
AGE_COUNTS_TITLE = "Unregulated Drug Deaths by Age Group"
AGE_RATES_TITLE = "Age-Specific Unregulated Drug Death Rates per 100,000"
HSDA_COUNTS_TITLE = "Unregulated Drug Deaths by HSDA of Injury"
HSDA_RATES_TITLE = "Unregulated Drug Death Rates per 100,000 by HSDA of Injury"

# The monthly (grain "month") tables whose history is carried forward from scrape to scrape.
MONTHLY_HISTORY_TITLES = frozenset({HA_COUNTS_TITLE, HA_RATES_TITLE, AGE_COUNTS_TITLE, AGE_RATES_TITLE,
                                    HSDA_COUNTS_TITLE, HSDA_RATES_TITLE})

_MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")
_MONTH_NAMES = ("January", "February", "March", "April", "May", "June", "July", "August", "September",
                "October", "November", "December")
# Exact abbreviations and full names only ("Marathon" is not March); "Sept" is a common variant.
_MONTH_LOOKUP = {**{a.lower(): i for i, a in enumerate(_MONTHS, 1)},
                 **{n.lower(): i for i, n in enumerate(_MONTH_NAMES, 1)}, "sept": 9}
# The newest monthly column may trail data_until by at most this many months; anything further means
# the stamp and the table disagree (e.g. a table leading the stamp would otherwise be read a year early).
MAX_MONTH_LAG = 2
_MONTH_HEADER = re.compile(r"(\d{4}) ([A-Za-z]{3})")
_YEAR_HEADER = re.compile(r"\d{4}")


def _clean(value):
    """Cell text with Power BI's non-breaking spaces normalised and the ends trimmed."""
    return str(value).replace("\xa0", " ").strip()


def _month_number(name):
    """1-12 from a month name or abbreviation ("Apr", "April", "Sept."), else ValueError."""
    number = _MONTH_LOOKUP.get(_clean(name).rstrip(".").lower())
    if number is None:
        raise ValueError(f"not a month: {name!r}")
    return number


def _month_header(year, month):
    return f"{year} {_MONTHS[month - 1]}"


#######################################################################################
#                              Pure parsing / history helpers                         #
#######################################################################################

def parse_refreshed(text):
    """The dashboard's "...refreshed 29 May 2026." stamp -> date (the version's scraped_on)."""
    match = re.search(r"refreshed\s+(\d{1,2})\s*([A-Za-z]+)\.?\s*(\d{4})", text.replace("\xa0", " "))
    if not match:
        raise ValueError(f"no refresh date in {text!r}")
    day, month, year = match.groups()
    return datetime.date(int(year), _month_number(month), int(day))


def parse_data_until(text):
    """The dashboard's "Data up to ... of Apr 2026." -> the first of that month (the data_until convention)."""
    match = re.search(r"\bof\s+([A-Za-z]+)\.?\s*(\d{4})", text.replace("\xa0", " "))
    if not match:
        raise ValueError(f"no data-until month in {text!r}")
    month, year = match.groups()
    return datetime.date(int(year), _month_number(month), 1)


def month_headers(labels, data_until):
    """Year-qualify a monthly table's bare month labels ("Apr", ..., "Apr") -> "YYYY Mon".

    Years are inferred right to left from data_until (the newest column is in data_until's year,
    or the year before when its month is later than data_until's -- a table lagging past a January),
    stepping back a year whenever the month does not decrease. Never reads the clock. Raises
    ValueError when the newest column would trail data_until by more than MAX_MONTH_LAG months --
    that is a stamp/table mismatch (a table leading the stamp would be labelled a year early, and
    fresh-wins merging would then overwrite a year of correct history)."""
    months = [_month_number(label) for label in labels]
    year = data_until.year if not months or months[-1] <= data_until.month else data_until.year - 1
    if months:
        lag = (data_until.year * 12 + data_until.month) - (year * 12 + months[-1])
        if lag > MAX_MONTH_LAG:
            raise ValueError(f"newest monthly column {labels[-1]!r} does not fit data_until {data_until:%Y-%m} "
                             f"(would trail it by {lag} months)")
    headers = []
    for index in range(len(months) - 1, -1, -1):
        if index < len(months) - 1 and months[index] >= months[index + 1]:
            year -= 1
        headers.append(_month_header(year, months[index]))
    headers.reverse()
    return headers


def period_sort_key(header):
    """ "2025 Apr" -> (2025, 4); ValueError for anything that is not a year-qualified month."""
    match = _MONTH_HEADER.fullmatch(_clean(header))
    if not match:
        raise ValueError(f"not a monthly period header: {header!r}")
    return int(match.group(1)), _month_number(match.group(2))


def table_grain(headers):
    """ "month" / "year" when every period header (all but the row-label column) is "YYYY Mon" /
    "YYYY"; None for any other layout (place-of-injury Number/Percent, LHA, occupation totals, ...)."""
    periods = [_clean(h) for h in list(headers)[1:]]
    if periods and all(_is_month_header(p) for p in periods):
        return "month"
    if periods and all(_YEAR_HEADER.fullmatch(p) for p in periods):
        return "year"
    return None


def _is_month_header(header):
    try:
        period_sort_key(header)
    except ValueError:
        return False
    return True


class _PowerBILinks(html.parser.HTMLParser):
    """Collects (href, link text) for every Power BI report link on a page."""

    def __init__(self):
        super().__init__()
        self.links, self._href, self._text = [], None, []

    def handle_starttag(self, tag, attrs):
        href = dict(attrs).get("href") or ""
        if tag == "a" and href.strip().startswith(_POWERBI_VIEW):
            self._href, self._text = href.strip(), []

    def handle_data(self, data):
        if self._href is not None:
            self._text.append(data)

    def handle_endtag(self, tag):
        if tag == "a" and self._href is not None:
            self.links.append((self._href, _clean(" ".join(self._text))))
            self._href = None


def find_dashboard_url(page_html):
    """The unregulated-drug-deaths dashboard link on the Coroners' statistical reports page. Raises
    (naming the Power BI links it did find) unless exactly one distinct link matches -- a guess here
    would scrape, and publish, some other dashboard."""
    parser = _PowerBILinks()
    parser.feed(page_html)
    matches = sorted({href for href, text in parser.links if _DASHBOARD_LINK_TEXT.search(text)})
    if len(matches) != 1:
        found = "; ".join(f"'{text}'" for _, text in parser.links) or "none"
        raise RuntimeError(f"expected one 'Unregulated Drug ...' Power BI link on {REPORTS_PAGE_URL}, found "
                           f"{len(matches)} (Power BI links on the page: {found})")
    return matches[0]


def open_dashboard(driver):
    """Start at the Coroners' statistical reports page, follow the dashboard link it lists, and
    return that link. Every scrape begins here."""
    driver.get(REPORTS_PAGE_URL)
    url = find_dashboard_url(driver.page_source)
    driver.get(url)
    return url


def _comparable(value):
    """A cell as something two versions can be compared on: None for blank, a float for a number
    (however it was stored), cleaned text otherwise."""
    if value is None or (isinstance(value, float) and value != value):
        return None
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return float(value)
    text = _clean(value)
    if not text:
        return None
    try:
        return float(text)
    except ValueError:
        return text


def _same(old, new):
    old, new = _comparable(old), _comparable(new)
    if isinstance(old, float) and isinstance(new, float):
        return abs(old - new) <= 1e-9
    return old == new


def history_losses(old_tables, new_tables, fresh_tables=None):
    """What a candidate version would LOSE or REWRITE of the monthly history the live version holds
    (all as read_tables() / index_tables() return them); empty = safe. The dashboard only shows a
    rolling window of months, so everything older exists only in our own accumulated workbook and
    must be carried forward untouched:
      * every monthly history table the live version has is still there;
      * every month and every row of it is still there;
      * every value in a month the dashboard no longer shows is unchanged. Months it does show may
        change -- the Coroners revise recent months.
    "No longer shows" is exact when `fresh_tables` (the scrape, before merging) is given: any month
    its table lacks. Without it -- an Upload, a manual file -- it is any month older than the
    candidate's newest ROLLING_WINDOW_MONTHS.
    A scheduled scrape satisfies all three by construction (merge_monthly); this is the net under an
    Upload, a manual file, or a future bug in the merge."""
    problems = []
    for (title, grain), old in sorted(old_tables.items(), key=str):
        if grain != "month" or title not in MONTHLY_HISTORY_TITLES:
            continue
        new = new_tables.get((title, "month"))
        if new is None:
            problems.append(f"monthly table '{title}' is missing")
            continue
        old_months = {period_sort_key(column): column for column in old.columns[1:]}
        new_months = {period_sort_key(column): column for column in new.columns[1:]}
        lost_months = sorted(set(old_months) - set(new_months))
        if lost_months:
            problems.append(f"'{title}': {len(lost_months)} month(s) of history missing "
                            f"({_month_header(*lost_months[0])} to {_month_header(*lost_months[-1])})")
        old_rows = {_clean(row[0]): dict(zip(old.columns[1:], row[1:])) for row in old.itertuples(index=False)}
        new_rows = {_clean(row[0]): dict(zip(new.columns[1:], row[1:])) for row in new.itertuples(index=False)}
        lost_rows = [label for label in old_rows if label not in new_rows]
        if lost_rows:
            problems.append(f"'{title}': row(s) missing: {', '.join(lost_rows)}")
        fresh = (fresh_tables or {}).get((title, "month"))
        if fresh is not None:
            shown = {period_sort_key(column) for column in fresh.columns[1:]}
            where = "months the dashboard no longer shows"
        else:
            shown = set(sorted(new_months)[-ROLLING_WINDOW_MONTHS:])
            where = f"months older than the dashboard's rolling {ROLLING_WINDOW_MONTHS} months"
        frozen = sorted((set(old_months) & set(new_months)) - shown)
        changed = [(label, month) for label in old_rows if label in new_rows for month in frozen
                   if not _same(old_rows[label][old_months[month]], new_rows[label][new_months[month]])]
        if changed:
            label, month = changed[0]
            problems.append(f"'{title}': {len(changed)} value(s) changed in {where}, "
                            f"e.g. {label} {_month_header(*month)}: "
                            f"{old_rows[label][old_months[month]]!r} -> {new_rows[label][new_months[month]]!r}")
    return problems


def read_tables(path):
    """{(title, grain): frame} from a workbook in the scraper's 3-row layout: row 0 = title (column B),
    row 1 = header, row 2 blank, data from row 3; column A is a junk index and is dropped. Frames have
    flat, nbsp-cleaned header columns (row label first) and object cells as stored. Titles repeat
    across grains (yearly + 13-month heatmap/age tables), hence the grain in the key; an exact
    (title, grain) repeat keeps the first sheet. calamine, so the web image can read it too."""
    sheets = pandas.read_excel(path, sheet_name=None, header=None, dtype=object, engine="calamine")
    tables = {}
    for sheet in sheets.values():
        if sheet.shape[0] < 2 or sheet.shape[1] < 2:
            continue
        title = sheet.iat[0, 1]
        if not isinstance(title, str) or not _clean(title):
            continue
        headers = [_clean(h) for h in sheet.iloc[1, 1:].tolist()]
        body = sheet.iloc[3:, 1:].dropna(how="all")
        frame = pandas.DataFrame(body.values.tolist(), columns=headers, dtype=object)
        tables.setdefault((_clean(title), table_grain(headers)), frame)
    return tables


def index_tables(tables):
    """[(title, frame)] (a scrape, before it is written) -> {(title, grain): frame} keyed and
    header-cleaned exactly as read_tables() keys the written workbook (an exact (title, grain) repeat
    keeps the first), so the tier-1 checks can run on a scrape before anything is merged onto it."""
    out = {}
    for title, frame in tables:
        if not isinstance(title, str) or not _clean(title):
            continue
        headers = [_clean(h) for h in frame.columns]
        frame = frame.copy()
        frame.columns = headers
        out.setdefault((_clean(title), table_grain(headers)), frame)
    return out


def fresh_problems(tables):
    """The tier-1 contract's problems (registry.coroners_problems) for a fresh scrape, before any
    history is merged onto it: the merge appends rows only the previous version has, so a table that
    lost a row (e.g. a health authority) would pass tier 1 after the merge with that row back-filled
    from stale history and blank for the new months."""
    from data_scraping.registry import coroners_problems
    return coroners_problems(index_tables(tables))


def write_workbook(path, tables):
    """Write [(title, frame)] as positional "Table N" sheets with (title, header) MultiIndex columns --
    the layout every reader of this file (cleaner, validator, read_tables) expects."""
    with pandas.ExcelWriter(path, engine="openpyxl") as writer:
        for index, (title, frame) in enumerate(tables, start=1):
            out = frame.reset_index(drop=True)
            out.columns = pandas.MultiIndex.from_product([[title], list(frame.columns)])
            out.to_excel(writer, sheet_name=f"Table {index}")


def merge_monthly(previous, fresh):
    """One monthly table from an older version and a fresh scrape: the union of month columns in
    chronological order, the fresh value wherever the fresh scrape has the month (Coroners revises
    recent months, so fresh wins -- blanks included), previous values for older months, and rows
    only the previous version has appended after the fresh rows. Labels match nbsp-insensitively.
    Raises ValueError when the previous version's newest month is later than the fresh table's: a
    mislabelled history (e.g. a bootstrap file read a year late) would otherwise be carried forward
    for good as a "future" month the fresh scrape can never overwrite."""
    prev_periods = {period_sort_key(c): c for c in previous.columns[1:]}
    fresh_periods = {period_sort_key(c): c for c in fresh.columns[1:]}
    if prev_periods and fresh_periods and max(prev_periods) > max(fresh_periods):
        raise ValueError(f"'{_clean(fresh.columns[0])}' history ends at {_month_header(*max(prev_periods))}, "
                         f"after the fresh table's newest month {_month_header(*max(fresh_periods))} -- the "
                         f"history file is mislabelled or the dashboard went backwards; refusing to merge")
    keys = sorted(set(prev_periods) | set(fresh_periods))

    prev_rows = {}
    for row in previous.itertuples(index=False):
        prev_rows.setdefault(_clean(row[0]), dict(zip(previous.columns[1:], row[1:])))
    fresh_labels = set()
    out = []
    for row in fresh.itertuples(index=False):
        label = _clean(row[0])
        fresh_labels.add(label)
        values = dict(zip(fresh.columns[1:], row[1:]))
        old = prev_rows.get(label, {})
        out.append([row[0], *(values[fresh_periods[k]] if k in fresh_periods else old.get(prev_periods[k])
                              for k in keys)])
    for row in previous.itertuples(index=False):
        label = _clean(row[0])
        if label in fresh_labels:
            continue
        fresh_labels.add(label)   # a label repeated in previous is appended once
        values = prev_rows[label]
        out.append([row[0], *(values.get(prev_periods[k]) if k in prev_periods else None for k in keys)])
    return pandas.DataFrame(out, columns=[fresh.columns[0], *(_month_header(*k) for k in keys)], dtype=object)


def history_path(ctx):
    """Where the monthly history to merge comes from: the live published version (downloaded into
    the work dir), else the committed seed, else None (history starts at the fresh 13 months)."""
    if ctx.active:
        history_dir = os.path.join(ctx.work_dir, "history")
        os.makedirs(history_dir, exist_ok=True)
        dest = os.path.join(history_dir, "active.xlsx")
        ctx.fetch_active(dest)
        return dest
    if os.path.exists(SEED_PATH):
        return SEED_PATH
    ctx.log.warning("No active BC Coroners version and no committed seed at %s; monthly history starts "
                    "at the dashboard's 13 months", SEED_PATH)
    return None


def history_label(ctx, path):
    """How an error names the history a merge read: the committed seed, or the live version by its
    archive key (never the temp download path)."""
    if path == SEED_PATH:
        return f"the committed seed ({SEED_PATH})"
    return f"the active version ({ctx.active.s3_key})" if ctx.active else path


def accumulate_history(tables, history_path, label=None):
    """Merge each monthly history title in `tables` ([(title, frame)] from a scrape) onto the same
    (title, "month") table in the workbook at history_path (named `label` in errors). Yearly tables,
    other titles, and titles the history lacks pass through unchanged; order (= positional sheet
    names) is preserved. Raises ValueError naming every monthly history table the history has but
    the scrape did not produce at month grain -- publishing without it would drop that accumulated
    history for good."""
    if history_path is None:
        return list(tables)
    history = read_tables(history_path)
    out = []
    merged = set()
    for title, frame in tables:
        key = (_clean(title), "month")
        if key[0] in MONTHLY_HISTORY_TITLES and table_grain(frame.columns) == "month" and key in history:
            frame = merge_monthly(history[key], frame)
            merged.add(key)
        out.append((title, frame))
    lost = sorted(title for title, grain in history
                  if grain == "month" and title in MONTHLY_HISTORY_TITLES and (title, grain) not in merged)
    if lost:
        raise ValueError(f"the scrape lacks monthly tables whose history is in {label or history_path}: {lost}. "
                         f"If the dashboard renamed or retired one, update MONTHLY_HISTORY_TITLES (and the "
                         f"title constants) in data_scraping/sources/bcCoronersReport.py -- and, if that title "
                         f"is seeded, bc_coroners_history_seed.SEED_TABLES and the committed seed workbook -- "
                         f"so its history is carried over under the new title rather than dropped")
    return out


#######################################################################################
#                                       Scrape                                        #
#######################################################################################

def scrape(ctx):
    scraped_on, data_until = _dashboard_dates(ctx.driver)
    ctx.log.info("BC Coroners dashboard refreshed %s with data up to %s", scraped_on, data_until)
    if ctx.active and ctx.active.scraped_on and scraped_on <= ctx.active.scraped_on:
        return ScrapeResult.no_new_data(f"dashboard refreshed {scraped_on}, active version {ctx.active.scraped_on}")
    previous = history_path(ctx)   # before the long page scrape, so a storage error fails fast
    tables = scrape_pages(ctx.driver, data_until, ctx.log)
    # Tier 1 on the FRESH tables, before the merge can hide a lost row (fresh_problems); the
    # orchestrator still runs tier 1 on the merged workbook afterwards.
    problems = fresh_problems(tables)
    if problems:
        raise ValueError("BC Coroners scrape failed the contract before merging history: " + "; ".join(problems))
    fresh = index_tables(tables)
    for (title, grain), frame in sorted(fresh.items(), key=str):
        if grain == "month" and title in MONTHLY_HISTORY_TITLES:
            ctx.log.info("BC Coroners fresh monthly table '%s': %d months, %s to %s", title,
                         len(frame.columns) - 1, frame.columns[1], frame.columns[-1])
    tables = accumulate_history(tables, previous, history_label(ctx, previous))
    if previous is not None:
        # The merge must only ever ADD to the history: nothing missing, and nothing changed in a
        # month this scrape did not itself read off the dashboard. Checked before anything is written.
        losses = history_losses(read_tables(previous), index_tables(tables), fresh)
        if losses:
            raise ValueError(f"BC Coroners merge would lose or rewrite history held in "
                             f"{history_label(ctx, previous)}: " + "; ".join(losses))
    if previous is not None and previous != SEED_PATH and os.path.exists(SEED_PATH):
        # The bootstrap published the pre-history 13-month workbook as the first active version, so
        # the seed is layered under it too (oldest last: the active version wins over the seed).
        # Idempotent once a published version has absorbed the seed.
        tables = accumulate_history(tables, SEED_PATH, history_label(ctx, SEED_PATH))
    path = os.path.join(ctx.work_dir, f"{scraped_on:%Y%m%d}_{data_until:%Y%m%d}_{KEY}.xlsx")
    write_workbook(path, tables)
    return ScrapeResult.new_data(path, data_until, scraped_on)


def _dashboard_dates(driver):
    """Find the dashboard from the Coroners' reports page, load it, and read its (refreshed,
    data-until) header stamps."""
    from selenium.webdriver.common.by import By
    from selenium.webdriver.support import expected_conditions
    from selenium.webdriver.support.ui import WebDriverWait

    open_dashboard(driver)
    time.sleep(5)  # Wait for page to finish loading and settle so that we don't get stale element errors
    refreshed = WebDriverWait(driver, 15).until(expected_conditions.presence_of_element_located(
        (By.XPATH, "//*[contains(text(), 'refreshed')]"))).text
    until = WebDriverWait(driver, 15).until(expected_conditions.presence_of_element_located(
        (By.XPATH, "//*[contains(text(), 'Data up to')]"))).text
    return parse_refreshed(refreshed), parse_data_until(until)


# Scrape every dashboard page (the driver is already on the dashboard) -> [(title, frame)] in page
# order; frames have flat header columns (row label first).
def scrape_pages(driver, data_until, log, expected_pages=19):
    import bs4
    from selenium.common.exceptions import ElementClickInterceptedException, StaleElementReferenceException
    from selenium.webdriver.common.by import By
    from selenium.webdriver.support import expected_conditions
    from selenium.webdriver.support.ui import WebDriverWait

    def grid_html(attempts=20, settle=1.0):
        """The HTML of every table grid on the current page, read once it has stopped changing.
        Power BI redraws grids as a page (or a Monthly/Yearly toggle) loads: a grid found a moment
        ago can be gone by the time it is read (stale element), or still be the previous view's. So
        read, wait, read again, and only return when two reads in a row are identical."""
        previous = None
        for _ in range(attempts):
            try:
                grids = WebDriverWait(driver, 10).until(expected_conditions.presence_of_all_elements_located((By.XPATH, GRID_XPATH)))
                current = [grid.get_attribute("outerHTML") for grid in grids]
            except StaleElementReferenceException:
                previous = None
                time.sleep(settle)
                continue
            if current == previous:
                return current
            previous = current
            time.sleep(settle)
        raise RuntimeError(f"the dashboard's tables were still changing after {attempts} reads")

    tables = []
    pages = WebDriverWait(driver, 10).until(expected_conditions.presence_of_element_located((By.XPATH, "//a[@class='middleText']"))).text.split("of")[1].strip()
    if int(pages) != expected_pages:
        log.warning("Expected %s pages, but found %s pages; proceeding, but the scrape is likely to fail "
                    "or miss data -- check the source for changes", expected_pages, pages)
    next_button = WebDriverWait(driver, 10).until(expected_conditions.presence_of_element_located((By.XPATH, NEXT_PAGE_XPATH)))

    # BC Page: There's only one table on this page so we can just find it and load it to a dataframe!
    next_button.click()
    grid_area = grid_html()[0]
    table = bs4.BeautifulSoup(grid_area, "html.parser")
    tables.append(parse_powerBI_table(table))

    # Age Group Page: there are two tables and a monthly/yearly toggle. Tables must be scraped and then toggled and scraped again
    next_button.click()
    grids = grid_html()
    for grid in grids:
        table = bs4.BeautifulSoup(grid, "html.parser")
        tables.append(parse_powerBI_table(table))
    WebDriverWait(driver, 10).until(expected_conditions.presence_of_element_located((By.XPATH, MONTHLY_TOGGLE_XPATH))).click()
    grids = grid_html()
    for grid in grids:
        table = bs4.BeautifulSoup(grid, "html.parser")
        tables.append(parse_powerBI_table(table, "monthly", data_until=data_until))

    # Sex Page: there are options for each health authority. These must be toggled and scraped
    next_button.click()
    options = WebDriverWait(driver, 10).until(expected_conditions.presence_of_all_elements_located((By.XPATH, "//div[contains(@class, 'slicerItemsContainer')]/div/div[@role='option']")))
    for option in options:
        option.click()
        time.sleep(2) # Wait for the new table values to load
        grids = grid_html()
        for grid in grids:
            table = bs4.BeautifulSoup(grid, "html.parser")
            tables.append(parse_powerBI_table(table, add_to_title=f"{option.text} Health Authority"))

    # HA Year Page: Nothing special on the next page, just pull the tables
    next_button.click()
    grids = grid_html()
    for grid in grids:
        table = bs4.BeautifulSoup(grid, "html.parser")
        tables.append(parse_powerBI_table(table))

    # HA Monthly Page: Same for the next page, but it's montly data so need to specify that in the table parser
    next_button.click()
    grids = grid_html()
    for grid in grids:
        table = bs4.BeautifulSoup(grid, "html.parser")
        tables.append(parse_powerBI_table(table, extra_header="monthly", data_until=data_until))

    # HSDA page: Need to toggle yearly/monthly to pull all data from the tables
    next_button.click()
    grids = grid_html()
    for grid in grids:
        table = bs4.BeautifulSoup(grid, "html.parser")
        tables.append(parse_powerBI_table(table))
    WebDriverWait(driver, 10).until(expected_conditions.presence_of_element_located((By.XPATH, MONTHLY_TOGGLE_XPATH))).click()
    grids = grid_html()
    for grid in grids:
        table = bs4.BeautifulSoup(grid, "html.parser")
        tables.append(parse_powerBI_table(table, "monthly", data_until=data_until))

    # LHA Page: No toggles needed, just pull from the page
    next_button.click()
    grids = grid_html()
    for grid in grids:
        table = bs4.BeautifulSoup(grid, "html.parser")
        tables.append(parse_powerBI_table(table, special_rows=True))

    # Township of Injury Page: No toggles, but one table has a monthly header
    next_button.click()
    grids = grid_html()
    for grid in grids:
        table = bs4.BeautifulSoup(grid, "html.parser")
        tables.append(parse_table_either_header(table, data_until))

    # Place of Injury Page: No toggles, but there's a Number/Percent for each year
    next_button.click()
    grid_area = grid_html()[0]
    table = bs4.BeautifulSoup(grid_area, "html.parser")
    tables.append(parse_powerBI_table(table, "yearly", data_until=data_until))

    # Drugs Involved Page: The table first needs to be pulled, and then Health Authority must be toggled, but Skip the "Select All" option
    next_button.click()
    grid_area = grid_html()[0]
    table = bs4.BeautifulSoup(grid_area, "html.parser")
    tables.append(parse_powerBI_table(table))
    options = WebDriverWait(driver, 10).until(expected_conditions.presence_of_all_elements_located((By.XPATH, "//div[contains(@class, 'slicerItemsContainer')]/div/div[@role='option']")))
    for option in options:
        if option.text.lower() != "select all":
            option.click()
            time.sleep(2)
            grids = grid_html()
            for grid in grids:
                table = bs4.BeautifulSoup(grid, "html.parser")
                tables.append(parse_powerBI_table(table, add_to_title=f"{option.text} Health Authority"))

    # Fentanyl Detected Page: This has a graph, need to ask PowerBI to show as a table, then scrape the table, and go back to the graph to click relevant options
    next_button.click()
    drugs = ["Carfentanil", "Xylazine", "Medetomidine"]
    graph = WebDriverWait(driver, 10).until(expected_conditions.presence_of_element_located((By.XPATH, "//div[contains(@class, 'hundredPercentStackedColumnChart')]")))
    show_as_table(tables, driver, graph, add_to_title="All Health Authorities")
    options = WebDriverWait(driver, 10).until(expected_conditions.presence_of_all_elements_located((By.XPATH, "//div[contains(@class, 'slicerItemsContainer')]/div/div[@role='option']")))
    len_options = len(options)
    clicked = ["select all"]
    while len(clicked) != len_options:
        try:
            for option in options:
                if option.text.lower() not in clicked:
                    clicked.append(option.text.lower())
                    option.click()
                    time.sleep(2)
                    graph = WebDriverWait(driver, 10).until(expected_conditions.presence_of_element_located((By.XPATH, "//div[contains(@class, 'hundredPercentStackedColumnChart')]")))
                    show_as_table(tables, driver, graph, add_to_title=f"{option.text} Health Authority")
        except StaleElementReferenceException:
            options = WebDriverWait(driver, 10).until(expected_conditions.presence_of_all_elements_located((By.XPATH, "//div[contains(@class, 'slicerItemsContainer')]/div/div[@role='option']")))
    # Repeat this with the carfentanil and other drugs
    for drug in drugs:
        WebDriverWait(driver, 10).until(expected_conditions.presence_of_element_located((By.XPATH, f"//*[contains(text(), '{drug}')]/ancestor-or-self::visual-modern"))).click()
        graph = WebDriverWait(driver, 10).until(expected_conditions.presence_of_element_located((By.XPATH, DRUG_CHART_XPATH)))
        show_as_table(tables, driver, graph, add_to_title="All Health Authorities")
        options = WebDriverWait(driver, 10).until(expected_conditions.presence_of_all_elements_located((By.XPATH, "//div[contains(@class, 'slicerItemsContainer')]/div/div[@role='option']")))
        len_options = len(options)
        clicked = ["select all"]
        while len(clicked) != len_options:
            try:
                for option in options:
                    if option.text.lower() not in clicked:
                        clicked.append(option.text.lower())
                        option.click()
                        time.sleep(2)
                        graph = WebDriverWait(driver, 10).until(expected_conditions.presence_of_element_located((By.XPATH, DRUG_CHART_XPATH)))
                        show_as_table(tables, driver, graph, add_to_title=f"{option.text} Health Authority")
            except StaleElementReferenceException:
                options = WebDriverWait(driver, 10).until(expected_conditions.presence_of_all_elements_located((By.XPATH, "//div[contains(@class, 'slicerItemsContainer')]/div/div[@role='option']")))

    # Fentanyl Concentration Page: A Graph, like previously, but without the Carfentanil option, so once over will do nicely
    next_button.click()
    graph = WebDriverWait(driver, 10).until(expected_conditions.presence_of_element_located((By.XPATH, "//div[contains(@class, 'hundredPercentStackedColumnChart')]")))
    show_as_table(tables, driver, graph, add_to_title="All Health Authorities")
    options = WebDriverWait(driver, 10).until(expected_conditions.presence_of_all_elements_located((By.XPATH, "//div[contains(@class, 'slicerItemsContainer')]/div/div[@role='option']")))
    len_options = len(options)
    clicked = ["select all"]
    while len(clicked) != len_options:
        try:
            for option in options:
                if option.text.lower() not in clicked:
                    clicked.append(option.text.lower())
                    option.click()
                    time.sleep(2)
                    graph = WebDriverWait(driver, 10).until(expected_conditions.presence_of_element_located((By.XPATH, "//div[contains(@class, 'hundredPercentStackedColumnChart')]")))
                    show_as_table(tables, driver, graph, add_to_title=f"{option.text} Health Authority")
        except StaleElementReferenceException:
            options = WebDriverWait(driver, 10).until(expected_conditions.presence_of_all_elements_located((By.XPATH, "//div[contains(@class, 'slicerItemsContainer')]/div/div[@role='option']")))

    #Expedited Tox 1 Page: Just need to pull the data from the chart that's beside the graph on the page
    next_button.click()
    grid = grid_html()[0]
    table = bs4.BeautifulSoup(grid, "html.parser")
    tables.append(parse_powerBI_table(table))
    options = WebDriverWait(driver, 10).until(expected_conditions.presence_of_all_elements_located((By.XPATH, "//div[contains(@class, 'slicerItemsContainer')]/div/div[@role='option']")))
    len_options = len(options)
    clicked = ["select all"]
    while len(clicked) != len_options:
        try:
            for option in options:
                if option.text.lower() not in clicked:
                    option.click()
                    clicked.append(option.text.lower())
                    time.sleep(2)
                    grid = grid_html()[0]
                    table = bs4.BeautifulSoup(grid, "html.parser")
                    tables.append(parse_powerBI_table(table, add_to_title=f"{option.text} Health Authority"))
        except StaleElementReferenceException:
            options = WebDriverWait(driver, 10).until(expected_conditions.presence_of_all_elements_located((By.XPATH, "//div[contains(@class, 'slicerItemsContainer')]/div/div[@role='option']")))

    # Expedited Tox 2 Page: The page is a graph with two sets of options. For each year and each health authority, we need to pull the data by requesting the chart
    next_button.click()
    graph = WebDriverWait(driver, 10).until(expected_conditions.presence_of_element_located((By.XPATH, "//*[@class='cartesianChart']")))
    show_as_table(tables, driver, graph, add_to_title="All Health Authorities")
    options = WebDriverWait(driver, 10).until(expected_conditions.presence_of_all_elements_located((By.XPATH, "//div[contains(@class, 'slicerItemsContainer')]/div/div[@role='option']")))
    len_options = len(options)
    clicked = ["select all"]
    while len(clicked) != len_options:
        try:
            for option in options:
                if option.text.lower() not in clicked:
                    clicked.append(option.text.lower())
                    option.click()
                    time.sleep(2)
                    graph = WebDriverWait(driver, 10).until(expected_conditions.presence_of_element_located((By.XPATH, DRUG_CHART_XPATH)))
                    show_as_table(tables, driver, graph, add_to_title=f"{option.text} Health Authority")
                if len(clicked) == len_options: # If it's the last option, click it again to turn it off and get the "overall" for the next year
                    option.click()
        except StaleElementReferenceException:
            options = WebDriverWait(driver, 10).until(expected_conditions.presence_of_all_elements_located((By.XPATH, "//div[contains(@class, 'slicerItemsContainer')]/div/div[@role='option']")))
    # Repeat this with each of the year options, a nested loop is used here to iterate over each of the options for eahc of the years
    years = WebDriverWait(driver, 10).until(expected_conditions.presence_of_all_elements_located((By.XPATH, "//div[contains(@class, 'slicerCheckbox')]/..")))
    len_years = len(years)
    years_collected = []
    while len(years_collected) != len_years:
        try:
            for year in years:
                year_text = year.text
                if year_text not in years_collected:
                    years_collected.append(year_text)
                    year.click()
                    time.sleep(2)
                    options = WebDriverWait(driver, 10).until(expected_conditions.presence_of_all_elements_located((By.XPATH, "//div[contains(@class, 'slicerItemsContainer')]/div/div[@role='option']")))
                    len_options = len(options)
                    clicked = []
                    while len(clicked) != len_options:
                        try:
                            for option in options:
                                if option.text.lower() not in clicked:
                                    title_change_flag = False
                                    clicked.append(option.text.lower())
                                    option.click()
                                    time.sleep(2)
                                    if option.text.lower() == "select all":
                                        option.click()
                                        time.sleep(2)
                                        title_change_flag = True
                                    graph = WebDriverWait(driver, 10).until(expected_conditions.presence_of_element_located((By.XPATH, DRUG_CHART_XPATH)))
                                    show_as_table(tables, driver, graph, add_to_title=(f"{year_text} {option.text} Health Authority" if not title_change_flag else f"{year_text} All Health Authorities"))
                        except StaleElementReferenceException:
                            options = WebDriverWait(driver, 10).until(expected_conditions.presence_of_all_elements_located((By.XPATH, "//div[contains(@class, 'slicerItemsContainer')]/div/div[@role='option']")))
        except (StaleElementReferenceException, ElementClickInterceptedException):
            log.warning("An exception occurred clicking a year; refreshing the years list and trying again")
            time.sleep(2)
            years = WebDriverWait(driver, 10).until(expected_conditions.presence_of_all_elements_located((By.XPATH, "//div[contains(@class, 'slicerCheckbox')]/..")))

    #Mode of Consumption Page: It's just a graph with the single set of options, can re-use code already written
    next_button.click()
    graph = WebDriverWait(driver, 10).until(expected_conditions.presence_of_element_located((By.XPATH, "//*[contains(@class, 'cartesianChart')]")))
    show_as_table(tables, driver, graph, add_to_title="All Health Authorities")
    options = WebDriverWait(driver, 10).until(expected_conditions.presence_of_all_elements_located((By.XPATH, "//div[contains(@class, 'slicerItemsContainer')]/div/div[@role='option']")))
    len_options = len(options)
    clicked = ["select all"]
    while len(clicked) != len_options:
        try:
            for option in options:
                if option.text.lower() not in clicked:
                    clicked.append(option.text.lower())
                    option.click()
                    time.sleep(2)
                    graph = WebDriverWait(driver, 10).until(expected_conditions.presence_of_element_located((By.XPATH, "//*[@class='cartesianChart']")))
                    show_as_table(tables, driver, graph, add_to_title=f"{option.text} Health Authority")
        except StaleElementReferenceException:
            options = WebDriverWait(driver, 10).until(expected_conditions.presence_of_all_elements_located((By.XPATH, "//div[contains(@class, 'slicerItemsContainer')]/div/div[@role='option']")))

    # Income Assistance Day Page: Just a single graph on this page, so we can just find the chart and pass it into the show as table function
    next_button.click()
    graph = WebDriverWait(driver, 10).until(expected_conditions.presence_of_element_located((By.XPATH, "//*[@class='cartesianChart']")))
    show_as_table(tables, driver, graph)

    #Occupation Industry Page: A table with options to filter by health authority. 
    next_button.click()
    grid_area = grid_html()[0]
    table = bs4.BeautifulSoup(grid_area, "html.parser")
    tables.append(parse_powerBI_table(table, full_title="Unregulated Drug Deaths - Occupation Industry"))
    options = WebDriverWait(driver, 10).until(expected_conditions.presence_of_all_elements_located((By.XPATH, "//div[contains(@class, 'slicerItemsContainer')]/div/div[@role='option']")))
    for option in options:
        if option.text.lower() != "select all":
            option.click()
            time.sleep(2)
            grids = grid_html()
            for grid in grids:
                table = bs4.BeautifulSoup(grid, "html.parser")
                tables.append(parse_powerBI_table(table, full_title = "Unregulated Drug Deaths - Occupation Industry", add_to_title=f"{option.text} Health Authority"))
    return tables


# Function that clicks the provided graph and appends the table(s) generated by PowerBI to `tables`
def show_as_table(tables, driver, graph, add_to_title = None):
    import bs4
    from selenium.webdriver import ActionChains
    from selenium.webdriver.common.by import By
    from selenium.webdriver.support import expected_conditions
    from selenium.webdriver.support.ui import WebDriverWait

    ActionChains(driver).context_click(graph).perform()
    WebDriverWait(driver, 10).until(expected_conditions.presence_of_element_located((By.XPATH, SHOW_AS_TABLE_XPATH))).click()
    grids = WebDriverWait(driver, 10).until(expected_conditions.presence_of_all_elements_located((By.XPATH, POPOUT_GRID_XPATH)))
    grids = [grid.get_attribute("outerHTML") for grid in grids]
    title = WebDriverWait(driver, 10).until(expected_conditions.presence_of_element_located((By.XPATH, POPOUT_TITLE_XPATH))).text
    for grid in grids:
        table = bs4.BeautifulSoup(grid, "html.parser")
        tables.append(parse_powerBI_table(table, full_title=title, add_to_title=add_to_title))
    WebDriverWait(driver, 10).until(expected_conditions.presence_of_element_located((By.XPATH, BACK_TO_REPORT_XPATH))).click()

# Function that parses a PowerBI table (a bs4 soup) into a (title, frame) pair. The monthly and
# yearly layouts carry bare month / repeated measure headers whose years come from data_until.
def parse_powerBI_table(table, extra_header=None, special_rows = False, full_title = None, add_to_title = None, data_until = None):
    if full_title:
        table_title = full_title
    else:
        table_title = table.find("div", {"class": "visualTitleArea"}).text
    if add_to_title:
        table_title = f"{add_to_title}: {table_title}"
    rows = table.find_all("div", {"role": "row"})
    if not extra_header:
        header = rows.pop(0).find_all("div", {"role": "columnheader"})
        header = [column.text for column in header]
    elif extra_header.lower() == "monthly":
        rows.pop(0)
        columns = rows.pop(0)
        columns = [cell.text.replace(u"\xa0", "") for cell in columns.find_all("div", {"role": "columnheader"})]
        header = [columns[0], *month_headers(columns[1:], data_until)]
    elif extra_header.lower() == "yearly":
        rows.pop(0)
        columns = rows.pop(0)
        columns = [cell.text.replace(u"\xa0", "") for cell in columns.find_all("div", {"role": "columnheader"})]
        current_year = data_until.year
        columns.reverse()
        repeat = []
        header = []
        repeat_set = False
        for index, column in enumerate(columns):
            if len(repeat) == 0:
                repeat.append(column)
            elif column != repeat[0] and repeat_set == False:
                repeat.append(column)
            elif column == repeat[0] and repeat_set == False:
                repeat_set = True
                current_year -= 1
            elif column == repeat[0] and repeat_set == True:
                current_year -= 1             
            if index != len(columns) - 1:
                column = f"{current_year} {column}"
            header.append(column)
        header.reverse()
    table_dataframe = pandas.DataFrame(columns=header)
    for row in rows:
        if not special_rows:
            row_header = row.find("div", {"role": "rowheader"}).text
        else:
            row_header = None
        row_data = [cell.text for cell in row.find_all("div", {"role": "gridcell"})]
        if row_header:
            row_data = [row_header, *row_data]
        table_dataframe.loc[len(table_dataframe)] = row_data
    return table_title, table_dataframe


def parse_table_either_header(table, data_until):
    """A table from a page that mixes plain tables with one whose header is monthly (Township of
    Injury): read it plainly, and as a monthly table when that does not fit. A monthly table has
    two header rows, so read plainly its month row is taken for a data row. On the live dashboard
    (run of 2026-12-22, the November 2026 report) that row has no row header: AttributeError. The
    other errors a table of the wrong shape can raise (cells that do not match the columns, a
    missing cell or key, a None where text was expected) are answered the same way, since the
    Coroners reshape the report from time to time. Anything else, the worker's time limit
    included, is not swallowed."""
    try:
        return parse_powerBI_table(table)
    except (AttributeError, ValueError, LookupError, TypeError):
        return parse_powerBI_table(table, "monthly", data_until=data_until)


def main(argv=None):
    """Manual run: scrape into a temp dir and copy the workbook into ./output. With --history PATH the
    workbook at PATH stands in for the live version (merged exactly as a pipeline scrape merges the
    active version, with the committed seed layered under it); without it only the seed, if present,
    is merged. Older files in ./output are left alone."""
    import logging
    from data_scraping.context import ActiveMeta, ScrapeContext

    parser = argparse.ArgumentParser(prog="python -m data_scraping.sources.bcCoronersReport",
                                     description="Scrape the BC Coroners dashboard into ./output.")
    parser.add_argument("--history", metavar="PATH",
                        help="the live version's workbook (download it from the archive) to merge the "
                             "monthly history onto -- required for a file that will be Uploaded")
    args = parser.parse_args(argv)
    active = fetch = None
    if args.history:
        history = os.path.abspath(args.history)
        if not os.path.isfile(history):
            parser.error(f"--history: no such file {history}")
        # scraped_on=None skips the "anything new?" check: a manual run always scrapes.
        active = ActiveMeta(data_until=None, scraped_on=None, s3_key=history)

        def fetch(_key, dest):
            shutil.copy(history, dest)
    logging.basicConfig(level=logging.INFO)
    out_dir = os.path.join(os.getcwd(), "output")
    os.makedirs(out_dir, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="bcc-manual-") as work_dir:
        ctx = ScrapeContext(work_dir, active, None, fetch_active=fetch)
        try:
            result = scrape(ctx)
        finally:
            ctx.close()
        print(result)
        if result.kind != "new_data":
            return 0
        base = args.history or (SEED_PATH if os.path.exists(SEED_PATH) else None)
        if base:
            losses = history_losses(read_tables(base), read_tables(result.path))
            if losses:
                # Kept for inspection in a sub-folder: the cleaner picks up any matching file directly
                # in ./output, and this one must not be read as data.
                refused_dir = os.path.join(out_dir, "refused")
                os.makedirs(refused_dir, exist_ok=True)
                refused = os.path.join(refused_dir, os.path.basename(result.path))
                shutil.copy(result.path, refused)
                print(f"REFUSED: against {base} this workbook would lose or rewrite history:")
                for loss in losses:
                    print(f"  - {loss}")
                print(f"Kept for inspection (not for upload): {refused}")
                return 1
            print(f"History check against {base}: nothing lost, nothing older than the rolling "
                  f"{ROLLING_WINDOW_MONTHS} months changed.")
        dest = os.path.join(out_dir, os.path.basename(result.path))
        shutil.copy(result.path, dest)
    print(f"Wrote {dest}")
    print("Reminder: older bcCoronersReport files in ./output are NOT deleted, and the cleaner "
          "(_read_coroners_workbook) reads the FIRST matching file it lists -- remove the older ones "
          "before running gen-visuals.")
    if not args.history:
        print("This workbook was NOT merged onto the live version's history: do not Upload it "
              "(re-run with --history <the live version's workbook>).")
    return 0


# Manual run: python -m data_scraping.sources.bcCoronersReport [--history PATH]  (see main())
if __name__ == "__main__":
    raise SystemExit(main())
