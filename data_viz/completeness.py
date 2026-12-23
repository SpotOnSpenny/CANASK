"""Which of a chart's periods are incomplete.

A source is published while its newest period is still filling up: in September the "2026" row of a
yearly table holds nine months, and a "2026-Q3" total may hold two. Drawn like any other value, it
reads as a drop. `partial_periods` names those periods so every chart can draw them apart (dotted
line to a hollow point, hatched bar, a marked slider step and table column, a note under the chart).

Nothing is stored. It is worked out when a page is served, from two things the data already has:

1. **The source's newest month of facts**, when it publishes monthly (BC Coroners, BCCSU, drug
   checking). A quarter or a year is complete only once its last month is in. This is the reliable
   signal, and it wins whenever it exists.
2. **The source's own "data up until" text** (`DataSources.data_until_str`, e.g. "June 14, 2026" or
   "February, 2026"), for a source with yearly facts only (Health Infobase, ODPRN, Saskatchewan,
   Nova Scotia): a year is complete once that date reaches December 31. With monthly facts the
   same text only decides whether the newest month itself is part-way through (a date in the
   middle of it, as BCCSU's "June 14").

The "data up until" date does NOT mean the same thing for every source (the day after the covered
period for Health Infobase, the first day of the last covered month for BC Coroners and Nova
Scotia, the last visit for BCCSU, the report's publication date for Saskatchewan), which is why it
is only trusted for the two questions above, where every one of those meanings gives the same
answer. The one known blind spot: a yearly-only source dated December 1 is read as "the year is not
finished", which is wrong if that source means "December is in". No source does that today.

Pure functions: no database, no Flask.
"""
import calendar
import datetime
import re

_UNTIL_FORMATS = (("%B %d, %Y", True), ("%B, %Y", False))
_YEAR = re.compile(r"^(\d{4})$")
_QUARTER = re.compile(r"^(\d{4})-Q([1-4])$")
_MONTH = re.compile(r"^(\d{4})-(0[1-9]|1[0-2])$")


def parse_until(text):
    """A source's "data up until" text -> (date, has_day), or None when it is missing or not a date
    we write. A month without a day ("February, 2026") is read as that month's last day."""
    for fmt, has_day in _UNTIL_FORMATS:
        try:
            parsed = datetime.datetime.strptime((text or "").strip(), fmt).date()
        except ValueError:
            continue
        if not has_day:
            parsed = parsed.replace(day=calendar.monthrange(parsed.year, parsed.month)[1])
        return parsed, has_day
    return None


def last_month_of(key):
    """(year, month) of the last month a period key covers; None for anything that is not a period
    key ("2026" -> (2026, 12), "2026-Q2" -> (2026, 6), "2026-04" -> (2026, 4))."""
    key = key or ""
    match = _YEAR.match(key)
    if match:
        return int(match.group(1)), 12
    match = _QUARTER.match(key)
    if match:
        return int(match.group(1)), int(match.group(2)) * 3
    match = _MONTH.match(key)
    if match:
        return int(match.group(1)), int(match.group(2))
    return None


def containing_periods(key):
    """The longer periods a key sits inside: a month's quarter and year, a quarter's year. The
    charts that take monthly facts add them up into quarters and years in the browser, so those
    totals need an answer too."""
    match = _MONTH.match(key or "")
    if match:
        year, month = match.group(1), int(match.group(2))
        return [f"{year}-Q{(month - 1) // 3 + 1}", year]
    match = _QUARTER.match(key or "")
    if match:
        return [match.group(1)]
    return []


def last_complete_month(last_month, until=None):
    """(year, month) of the newest month that is all in, for a source whose newest month of facts
    is `last_month` ("2026-06"). That month itself, unless the source's date falls part-way through
    it (after the 1st, before its last day): then the month before."""
    year, month = last_month_of(last_month)
    if until:
        date, has_day = until
        days = calendar.monthrange(year, month)[1]
        if has_day and (date.year, date.month) == (year, month) and 1 < date.day < days:
            return (year, month - 1) if month > 1 else (year - 1, 12)
    return year, month


def partial_periods(keys, last_month=None, until_text=None):
    """The incomplete periods among `keys` (the period keys a visual has facts at) and the longer
    periods that contain them, sorted. `last_month`: the newest "YYYY-MM" the visual's SOURCE has
    facts for, or None when it publishes nothing monthly. `until_text`: the source's "data up
    until" text. With neither, nothing can be said and nothing is marked."""
    periods = {}
    for key in keys:
        for candidate in [key] + containing_periods(key):
            ends = last_month_of(candidate)
            if ends:
                periods[candidate] = ends
    until = parse_until(until_text)
    if last_month and last_month_of(last_month):
        done = last_complete_month(last_month, until)
        return sorted(key for key, ends in periods.items() if ends > done)
    if until:
        date = until[0]
        return sorted(key for key, (year, month) in periods.items()
                      if datetime.date(year, month, calendar.monthrange(year, month)[1]) > date)
    return []
