# How two cells of a source file are compared. One rule, used by tier 2's settled-revision check
# (data_scraping/checks.py) and by the Compare view (data_scraping/compare.py), so the percentage in
# a warning and the list of changes behind it always agree.

import math


def is_blank(value):
    if value is None:
        return True
    try:
        if value != value:            # NaN, and pandas' NA (whose comparison is itself NA) below
            return True
    except TypeError:
        return True                   # pandas.NA: "boolean value of NA is ambiguous"
    if isinstance(value, float) and math.isnan(value):
        return True
    return isinstance(value, str) and not value.replace("\xa0", " ").strip()


def as_number(value):
    """The value as a float, or None when it is blank or not a number (a marker such as "Suppr.")."""
    if isinstance(value, bool) or is_blank(value):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    try:
        return float(str(value).replace("\xa0", " ").strip())
    except ValueError:
        return None


def as_text(value):
    return "" if is_blank(value) else str(value).replace("\xa0", " ").strip()


def same_value(old, new):
    """Whether two cells hold the same thing: blank equals blank, numbers compare as numbers however
    they were stored (5, 5.0, "5"), anything else as trimmed text."""
    if is_blank(old) or is_blank(new):
        return is_blank(old) and is_blank(new)
    a, b = as_number(old), as_number(new)
    if a is not None and b is not None:
        return abs(a - b) <= 1e-9
    return as_text(old) == as_text(new)


def show(value):
    """A cell as text for a page: blank -> "", numbers without a trailing .0."""
    if is_blank(value):
        return ""
    if not isinstance(value, str) and not isinstance(value, bool):
        number = as_number(value)
        if number is not None:
            return f"{number:.10g}"
    return as_text(value)
