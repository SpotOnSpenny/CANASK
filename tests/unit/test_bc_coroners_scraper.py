import datetime as dt
import logging
import os

import pandas
import pytest

from data_scraping import registry
from data_scraping.context import ActiveMeta, ScrapeContext, ScrapeResult
from data_scraping.sources import bcCoronersReport as bcc

HA_COUNTS = "Unregulated Drug Deaths by Health Authority of Injury"
HA_RATES = "Unregulated Drug Death Rates per 100,000 by Health Authority of Injury"
AGE_COUNTS = "Unregulated Drug Deaths by Age Group"
AGE_RATES = "Age-Specific Unregulated Drug Death Rates per 100,000"
HSDA_COUNTS = "Unregulated Drug Deaths by HSDA of Injury"
TOWNSHIP_MONTHLY = "Unregulated Drug Deaths by Township of Injury and Month of Death"
MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")


def _months(start_year, start_month, count):
    out, year, month = [], start_year, start_month
    for _ in range(count):
        out.append(f"{year} {MONTHS[month - 1]}")
        month += 1
        if month == 13:
            year, month = year + 1, 1
    return out


def _frame(label, rows, periods):
    """rows: {row label: [values aligned to periods]}"""
    return pandas.DataFrame([[name, *values] for name, values in rows.items()], columns=[label, *periods],
                            dtype=object)


# ---------------------------------------------------------------- date parsers

@pytest.mark.parametrize("text, expected", [
    ("Data last refreshed 29 May 2026.", dt.date(2026, 5, 29)),
    ("Data last refreshed\xa03 Apr. 2026", dt.date(2026, 4, 3)),
    ("refreshed 1 Sept 2025", dt.date(2025, 9, 1)),
])
def test_parse_refreshed(text, expected):
    assert bcc.parse_refreshed(text) == expected


@pytest.mark.parametrize("text, expected", [
    ("Data up to the end of Apr 2026.", dt.date(2026, 4, 1)),
    ("Data up to end of Dec. 2025", dt.date(2025, 12, 1)),
    ("Data up to end of\xa0January 2027", dt.date(2027, 1, 1)),
])
def test_parse_data_until_is_first_of_month(text, expected):
    assert bcc.parse_data_until(text) == expected


@pytest.mark.parametrize("func", [bcc.parse_refreshed, bcc.parse_data_until])
def test_date_parsers_reject_unrecognised_text(func):
    with pytest.raises(ValueError):
        func("nothing to see here")


# ---------------------------------------------------------------- month headers / sort key

def test_month_headers_rolling_window_crosses_year():
    labels = ["Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec", "Jan", "Feb", "Mar", "Apr"]
    assert bcc.month_headers(labels, dt.date(2026, 4, 1)) == _months(2025, 4, 13)


def test_month_headers_anchor_on_data_until_not_the_clock():
    # Scraped in Jan 2027 with data up to Nov 2026: the old datetime.now().year walk labelled
    # Nov 2026 as "2027 Nov". The year comes from data_until now.
    labels = ["Nov", "Dec", "Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov"]
    assert bcc.month_headers(labels, dt.date(2026, 11, 1)) == _months(2025, 11, 13)


def test_month_headers_table_lagging_data_until():
    # A table that stops a month before data_until (Dec vs Jan) belongs to the previous year.
    assert bcc.month_headers(["Nov", "Dec"], dt.date(2027, 1, 1)) == ["2026 Nov", "2026 Dec"]


def test_month_headers_normalise_nbsp_and_full_names():
    assert bcc.month_headers(["Mar\xa0", " April "], dt.date(2026, 4, 1)) == ["2026 Mar", "2026 Apr"]


def test_month_headers_reject_unknown_label():
    with pytest.raises(ValueError):
        bcc.month_headers(["Apr", "Total"], dt.date(2026, 4, 1))


# --- a page that mixes plain and monthly tables (parse_table_either_header) -----------------------

class _Node:
    """The little of a parsed page that parse_powerBI_table asks for (bs4 is not in the test image)."""

    def __init__(self, text="", children=(), **attrs):
        self.text, self.children, self.attrs = text, list(children), attrs

    def find_all(self, _tag, attrs):
        found = []
        for child in self.children:
            if all(child.attrs.get(key) == value for key, value in attrs.items()):
                found.append(child)
            found.extend(child.find_all(_tag, attrs))
        return found

    def find(self, _tag, attrs):
        found = self.find_all(_tag, attrs)
        return found[0] if found else None


def _cells(role, *texts):
    return [_Node(text, role=role) for text in texts]


def _row(*cells):
    return _Node(children=cells, role="row")


def _table(title, *rows):
    return _Node(children=[_Node(title, **{"class": "visualTitleArea"}), *rows])


def test_a_plain_table_on_a_mixed_page_is_read_plainly():
    table = _table("Deaths by Township of Injury, 2014-2025",
                   _row(*_cells("columnheader", "Injury Township", "2024", "2025")),
                   _row(*_cells("rowheader", "Vancouver"), *_cells("gridcell", "510", "470")))
    title, frame = bcc.parse_table_either_header(table, dt.date(2026, 10, 1))
    assert title == "Deaths by Township of Injury, 2014-2025"
    assert list(frame.columns) == ["Injury Township", "2024", "2025"]
    assert frame.values.tolist() == [["Vancouver", "510", "470"]]


@pytest.mark.parametrize("month_row_corner, error", [
    ([], AttributeError),                       # the month row has no row header at all
    (_cells("rowheader", ""), ValueError),      # an empty one: its cells then do not fit the columns
])
def test_a_monthly_table_on_a_mixed_page_is_read_as_monthly(month_row_corner, error):
    def table():
        return _table("Deaths by Township of Injury and Month of Death",
                      _row(*_cells("columnheader", "", "Month of Death")),
                      _row(*month_row_corner, *_cells("columnheader", "Injury Township", "Sep", "Oct")),
                      _row(*_cells("rowheader", "Vancouver"), *_cells("gridcell", "41", "38")))
    with pytest.raises(error):            # read plainly it does not fit, in the way this case names
        bcc.parse_powerBI_table(table())
    title, frame = bcc.parse_table_either_header(table(), dt.date(2026, 10, 1))
    assert title == "Deaths by Township of Injury and Month of Death"
    assert list(frame.columns) == ["Injury Township", "2026 Sep", "2026 Oct"]
    assert frame.values.tolist() == [["Vancouver", "41", "38"]]


def test_any_other_error_is_not_taken_for_a_monthly_table(monkeypatch):
    # The worker's soft time limit is an Exception raised wherever the code happens to be. It must
    # end the run with its own traceback, not be answered by reading the table a second time.
    class TimeLimit(Exception):
        pass

    calls = []

    def parse(table, *args, **kwargs):
        calls.append(args)
        raise TimeLimit()

    monkeypatch.setattr(bcc, "parse_powerBI_table", parse)
    with pytest.raises(TimeLimit):
        bcc.parse_table_either_header(object(), dt.date(2026, 10, 1))
    assert calls == [()]


def test_period_sort_key_orders_across_year_boundary():
    headers = ["2026 Jan", "2025 Dec", "2026\xa0Feb", "2025 Nov"]
    assert sorted(headers, key=bcc.period_sort_key) == ["2025 Nov", "2025 Dec", "2026 Jan", "2026\xa0Feb"]
    assert bcc.period_sort_key("2025 Apr") == (2025, 4)


@pytest.mark.parametrize("bad", ["2025", "Apr 2025", "2025 Foo", "HA_Name"])
def test_period_sort_key_rejects_non_month_headers(bad):
    with pytest.raises(ValueError):
        bcc.period_sort_key(bad)


# ---------------------------------------------------------------- read_tables / write_workbook

def test_read_tables_round_trip_keys_by_title_and_grain(tmp_path):
    path = str(tmp_path / "book.xlsx")
    yearly = _frame("Age Group\xa0", {"0-18": ["1", "2"], "Total": ["9", "8"]}, ["2025\xa0", "2026\xa0"])
    monthly = _frame("Age Group", {"0-18": ["4", ""], "Total": ["30", "31"]}, ["2026 Mar", "2026 Apr"])
    other = _frame("Place of Injury", {"Home": ["5", "50%"]}, ["2026 Number", "2026 Percent"])
    bcc.write_workbook(path, [(AGE_COUNTS, yearly), (AGE_COUNTS, monthly), ("Place", other)])

    tables = bcc.read_tables(path)
    assert set(tables) == {(AGE_COUNTS, "year"), (AGE_COUNTS, "month"), ("Place", None)}
    year_frame = tables[(AGE_COUNTS, "year")]
    assert list(year_frame.columns) == ["Age Group", "2025", "2026"]
    month_frame = tables[(AGE_COUNTS, "month")]
    assert list(month_frame.columns) == ["Age Group", "2026 Mar", "2026 Apr"]
    assert month_frame.iloc[1].tolist() == ["Total", "30", "31"]
    assert month_frame.iloc[0, 1] == "4"


def test_write_workbook_keeps_the_three_row_layout_and_positional_names(tmp_path):
    path = str(tmp_path / "book.xlsx")
    frame = _frame("HA_Name", {"Fraser": ["1", "2"]}, ["2026 Mar", "2026 Apr"])
    bcc.write_workbook(path, [(HA_COUNTS, frame), (AGE_COUNTS, frame)])
    raw = pandas.read_excel(path, sheet_name=None, header=None, engine="calamine")
    assert list(raw) == ["Table 1", "Table 2"]
    sheet = raw["Table 1"]
    assert sheet.iat[0, 1] == HA_COUNTS                       # row 0: title in column B
    assert sheet.iloc[1, 1:].tolist() == ["HA_Name", "2026 Mar", "2026 Apr"]   # row 1: header
    assert sheet.iloc[2].isna().all()                         # row 2: blank spacer
    assert sheet.iloc[3, 1:].tolist() == ["Fraser", "1", "2"]  # data from row 3


def test_read_tables_keeps_first_of_duplicate_titles(tmp_path):
    path = str(tmp_path / "book.xlsx")
    first = _frame("Year, Month", {"2026 Jan": ["1"]}, ["Frequency"])
    second = _frame("Year, Month", {"2026 Jan": ["2"]}, ["Frequency"])
    bcc.write_workbook(path, [("Carfentanil", first), ("Carfentanil", second)])
    assert bcc.read_tables(path)[("Carfentanil", None)].iloc[0].tolist() == ["2026 Jan", "1"]


# ---------------------------------------------------------------- merge_monthly

def test_merge_monthly_union_in_order_fresh_wins_and_rows_appended():
    prev_periods = _months(2025, 4, 13)        # 2025 Apr .. 2026 Apr
    fresh_periods = _months(2025, 6, 13)       # 2025 Jun .. 2026 Jun
    previous = _frame("HA_Name", {
        "Fraser": [f"p{i}" for i in range(13)],
        "Retired HA": [f"r{i}" for i in range(13)],
    }, prev_periods)
    fresh = _frame("HA_Name", {
        "Fraser": [f"f{i}" for i in range(13)],
        "New HA": [f"n{i}" for i in range(13)],
    }, fresh_periods)

    merged = bcc.merge_monthly(previous, fresh)

    assert list(merged.columns) == ["HA_Name", *_months(2025, 4, 15)]   # 13 -> 15, chronological
    assert merged["HA_Name"].tolist() == ["Fraser", "New HA", "Retired HA"]
    fraser = merged.iloc[0]
    assert fraser["2025 Apr"] == "p0" and fraser["2025 May"] == "p1"     # previous-only months kept
    assert fraser["2025 Jun"] == "f0" and fraser["2026 Apr"] == "f10"     # fresh wins on overlap
    assert fraser["2026 Jun"] == "f12"
    assert merged.iloc[1]["2025 Apr"] is None                           # fresh-only row: no history
    retired = merged.iloc[2]
    assert retired["2026 Apr"] == "r12" and retired["2026 May"] is None   # appended, gaps blank


def test_merge_monthly_fresh_blank_beats_previous_value():
    previous = _frame("Age Group", {"0-18": ["3", "4"]}, ["2026 Mar", "2026 Apr"])
    fresh = _frame("Age Group", {"0-18": ["", "5"]}, ["2026 Mar", "2026 Apr"])
    assert bcc.merge_monthly(previous, fresh).iloc[0].tolist() == ["0-18", "", "5"]


def test_merge_monthly_matches_labels_through_nbsp():
    previous = _frame("HA_Name", {"Fraser\xa0": ["1"]}, ["2026 Mar"])
    fresh = _frame("HA_Name", {"Fraser": ["2"]}, ["2026 Apr"])
    merged = bcc.merge_monthly(previous, fresh)
    assert merged.values.tolist() == [["Fraser", "1", "2"]]


def test_merge_monthly_rejects_non_month_columns():
    previous = _frame("HA_Name", {"Fraser": ["1"]}, ["2025"])
    fresh = _frame("HA_Name", {"Fraser": ["2"]}, ["2026 Apr"])
    with pytest.raises(ValueError):
        bcc.merge_monthly(previous, fresh)


# ---------------------------------------------------------------- history_path / accumulate_history

def _ctx(tmp_path, active=None, fetch_active=None):
    ctx = ScrapeContext(str(tmp_path), active, logging.getLogger("test.bcc"), fetch_active=fetch_active)
    ctx._driver = FakeDriver()
    return ctx


ACTIVE = ActiveMeta(data_until=dt.date(2026, 4, 1), scraped_on=dt.date(2026, 5, 29), s3_key="scrapes/bc/1.xlsx")


def test_history_path_prefers_the_active_version(tmp_path, monkeypatch):
    seed = tmp_path / "seed.xlsx"
    seed.write_bytes(b"seed")
    monkeypatch.setattr(bcc, "SEED_PATH", str(seed))
    calls = []

    def fetch(key, dest):
        calls.append((key, dest))
        with open(dest, "wb") as handle:
            handle.write(b"active")

    work = tmp_path / "work"
    work.mkdir()
    path = bcc.history_path(_ctx(work, ACTIVE, fetch))
    assert calls == [("scrapes/bc/1.xlsx", path)]
    assert path.startswith(str(work)) and "bcCoronersReport" not in os.path.basename(path)
    assert open(path, "rb").read() == b"active"


def test_history_path_falls_back_to_the_seed(tmp_path, monkeypatch):
    seed = tmp_path / "seed.xlsx"
    seed.write_bytes(b"seed")
    monkeypatch.setattr(bcc, "SEED_PATH", str(seed))
    assert bcc.history_path(_ctx(tmp_path)) == str(seed)


def test_history_path_none_with_a_warning(tmp_path, monkeypatch, caplog):
    monkeypatch.setattr(bcc, "SEED_PATH", str(tmp_path / "missing.xlsx"))
    with caplog.at_level(logging.WARNING, logger="test.bcc"):
        assert bcc.history_path(_ctx(tmp_path)) is None
    assert "seed" in caplog.text


def test_accumulate_history_without_history_is_a_no_op():
    tables = [(HA_COUNTS, _frame("HA_Name", {"Fraser": ["1"]}, ["2026 Apr"]))]
    assert bcc.accumulate_history(tables, None) == tables


def test_accumulate_history_merges_only_monthly_history_titles(tmp_path):
    history = str(tmp_path / "history.xlsx")
    bcc.write_workbook(history, [
        (AGE_COUNTS, _frame("Age Group", {"0-18": ["7"]}, ["2026"])),                 # yearly: never merged
        (AGE_COUNTS, _frame("Age Group", {"0-18": ["1"]}, ["2026 Feb"])),
        (TOWNSHIP_MONTHLY, _frame("Injury Township", {"Surrey": ["9"]}, ["2026 Feb"])),  # not a history title
    ])
    fresh = [
        (AGE_COUNTS, _frame("Age Group", {"0-18": ["2"]}, ["2027"])),
        (AGE_COUNTS, _frame("Age Group", {"0-18": ["3"]}, ["2026 Mar"])),
        (TOWNSHIP_MONTHLY, _frame("Injury Township", {"Surrey": ["4"]}, ["2026 Mar"])),
    ]
    out = bcc.accumulate_history(fresh, history)
    assert [title for title, _ in out] == [AGE_COUNTS, AGE_COUNTS, TOWNSHIP_MONTHLY]
    assert list(out[0][1].columns) == ["Age Group", "2027"]
    assert out[1][1].values.tolist() == [["0-18", "1", "3"]]
    assert list(out[2][1].columns) == ["Injury Township", "2026 Mar"]


# ---------------------------------------------------------------- scrape(ctx)

class FakeDriver:
    def get(self, url): pass
    def quit(self): pass


HA_ORDER = ["Fraser", "Interior", "Vancouver Coastal", "Island", "Northern", "British Columbia"]
AGES = ["0-18", "19-29", "30-39", "40-49", "50-59", "60-69", "70-79", "80+"]
YEARS = ["2025", "2026"]


def _canned_tables(periods):
    """A complete scrape (every table the tier-1 contract requires) whose first three sheets are
    Table 1, the yearly HA deaths table and the monthly HA deaths table (Fraser first, valued 0..n-1)."""
    n = len(periods)
    tables = [
        ("Unregulated Drug Deaths by Month", _frame("Month", {"January": ["1", "2"]}, YEARS)),
        (HA_COUNTS, _frame("HA_Name", {ha: ["1", "2"] for ha in HA_ORDER}, YEARS)),
        (HA_COUNTS, _frame("HA_Name", {"Fraser": [str(i) for i in range(n)],
                                       **{ha: ["10"] * n for ha in HA_ORDER[1:]}}, periods)),
    ]
    for title, label, rows in ((HA_RATES, "HA_Name", HA_ORDER), (AGE_COUNTS, "Age Group", AGES),
                               (AGE_RATES, "Age Group", AGES[:5])):
        tables.append((title, _frame(label, {r: ["1", "2"] for r in rows}, YEARS)))
        tables.append((title, _frame(label, {r: ["3"] * n for r in rows}, periods)))
    for ha in HA_ORDER:
        tables.append((f"{ha} Health Authority: Unregulated Drug Deaths by Sex",
                       _frame("Sex", {"Female": ["1", "2"], "Male": ["3", "4"], "Total": ["4", "6"]}, YEARS)))
        tables.append((f"{ha} Health Authority: Sex-Specific Unregulated Drug Death Rates per 100,000",
                       _frame("Sex", {"Female": ["1.5", "2"], "Male": ["3", "4.5"]}, YEARS)))
    tables.append(("Unregulated Drug Deaths by Drug Types Relevant to Death",
                   _frame("Drug", {f"Drug {i}": ["28.6%", "1"] for i in range(5)}, YEARS)))
    return tables


def _patch_dashboard(monkeypatch, scraped_on, data_until, tables):
    calls = []
    monkeypatch.setattr(bcc, "_dashboard_dates", lambda driver: (scraped_on, data_until))

    def pages(driver, until, log, expected_pages=19):
        calls.append(until)
        return tables

    monkeypatch.setattr(bcc, "scrape_pages", pages)
    return calls


def test_scrape_no_new_data_when_not_refreshed_since_active(tmp_path, monkeypatch):
    calls = _patch_dashboard(monkeypatch, dt.date(2026, 5, 29), dt.date(2026, 4, 1), [])
    result = bcc.scrape(_ctx(tmp_path, ACTIVE))
    assert result.kind == "no_new_data"
    assert calls == []                                         # cheap check: no page scrape
    assert os.listdir(tmp_path) == []


def test_scrape_merges_the_active_version_into_the_new_workbook(tmp_path, monkeypatch):
    monkeypatch.setattr(bcc, "SEED_PATH", str(tmp_path / "no-seed.xlsx"))
    previous = str(tmp_path / "prev.xlsx")
    bcc.write_workbook(previous, _canned_tables(_months(2025, 4, 13)))      # 2025 Apr .. 2026 Apr

    def fetch(key, dest):
        with open(previous, "rb") as src, open(dest, "wb") as out:
            out.write(src.read())

    work = tmp_path / "work"
    work.mkdir()
    fresh_periods = _months(2025, 6, 13)                                    # 2025 Jun .. 2026 Jun
    calls = _patch_dashboard(monkeypatch, dt.date(2026, 7, 28), dt.date(2026, 6, 1), _canned_tables(fresh_periods))

    result = bcc.scrape(_ctx(work, ACTIVE, fetch))

    assert calls == [dt.date(2026, 6, 1)]
    assert result.kind == "new_data"
    assert result.scraped_on == dt.date(2026, 7, 28) and result.data_until == dt.date(2026, 6, 1)
    assert os.path.dirname(result.path) == str(work)
    assert os.path.basename(result.path) == "20260728_20260601_bcCoronersReport.xlsx"
    assert pandas.ExcelFile(result.path).sheet_names == [f"Table {i}" for i in range(1, len(_canned_tables([])) + 1)]
    tables = bcc.read_tables(result.path)
    monthly = tables[(HA_COUNTS, "month")]
    assert list(monthly.columns)[1:] == _months(2025, 4, 15)
    assert monthly.iloc[0]["2025 Apr"] == "0" and monthly.iloc[0]["2025 Jun"] == "0"   # fresh index 0 = Jun
    assert monthly.iloc[0]["2026 Jun"] == "12"
    assert list(tables[(HA_COUNTS, "year")].columns) == ["HA_Name", "2025", "2026"]


def test_scrape_without_active_uses_the_seed(tmp_path, monkeypatch):
    seed = str(tmp_path / "seed.xlsx")
    bcc.write_workbook(seed, [(HA_COUNTS, _frame("HA_Name", {"Fraser": ["s"]}, ["2020 Jan"]))])
    monkeypatch.setattr(bcc, "SEED_PATH", seed)
    work = tmp_path / "work"
    work.mkdir()
    _patch_dashboard(monkeypatch, dt.date(2026, 7, 28), dt.date(2026, 6, 1), _canned_tables(_months(2025, 6, 13)))
    result = bcc.scrape(_ctx(work))
    monthly = bcc.read_tables(result.path)[(HA_COUNTS, "month")]
    assert list(monthly.columns)[1:] == ["2020 Jan", *_months(2025, 6, 13)]


def test_scrape_layers_the_seed_under_an_active_version(tmp_path, monkeypatch):
    # The bootstrap made the old 13-month workbook active, so the seed must still reach the merge;
    # the active version wins over the seed wherever both have a month.
    seed = str(tmp_path / "seed.xlsx")
    bcc.write_workbook(seed, [(HA_COUNTS, _frame("HA_Name", {"Fraser": ["s1", "s2"]}, ["2020 Jan", "2025 Apr"]))])
    monkeypatch.setattr(bcc, "SEED_PATH", seed)
    previous = str(tmp_path / "prev.xlsx")
    bcc.write_workbook(previous, _canned_tables(_months(2025, 4, 13)))

    def fetch(key, dest):
        with open(previous, "rb") as src, open(dest, "wb") as out:
            out.write(src.read())

    work = tmp_path / "work"
    work.mkdir()
    _patch_dashboard(monkeypatch, dt.date(2026, 7, 28), dt.date(2026, 6, 1), _canned_tables(_months(2025, 6, 13)))
    result = bcc.scrape(_ctx(work, ACTIVE, fetch))
    monthly = bcc.read_tables(result.path)[(HA_COUNTS, "month")]
    assert list(monthly.columns)[1:] == ["2020 Jan", *_months(2025, 4, 15)]
    assert monthly.iloc[0]["2020 Jan"] == "s1"
    assert monthly.iloc[0]["2025 Apr"] == "0"                  # active beats seed


def test_module_imports_without_selenium_or_bs4(monkeypatch):
    # The web image (and the contract validator) imports this module; Selenium and bs4 stay lazy.
    import importlib
    import sys
    for name in ("selenium", "bs4"):
        monkeypatch.setitem(sys.modules, name, None)        # any import of them now raises ImportError
    monkeypatch.delitem(sys.modules, "data_scraping.sources.bcCoronersReport")
    module = importlib.import_module("data_scraping.sources.bcCoronersReport")
    assert callable(module.scrape) and callable(module.read_tables)


# ---------------------------------------------------------------- review fix round 1

def test_month_headers_reject_a_table_leading_data_until():
    # Table ends May but the stamp says Apr 2026: the lag rule would label every column a year early.
    labels = ["May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec", "Jan", "Feb", "Mar", "Apr", "May"]
    with pytest.raises(ValueError, match="does not fit data_until"):
        bcc.month_headers(labels, dt.date(2026, 4, 1))


def test_month_headers_one_month_lag_across_a_year_boundary_still_works():
    labels = ["Dec", "Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]
    assert bcc.month_headers(labels, dt.date(2027, 1, 1)) == _months(2025, 12, 13)


@pytest.mark.parametrize("newest, data_until, ok", [
    ("Feb", dt.date(2026, 4, 1), True),    # 2 months behind: allowed
    ("Jan", dt.date(2026, 4, 1), False),   # 3 months behind: mismatch
    ("Jan", dt.date(2026, 12, 1), False),  # 11 months behind in the same year
    ("Nov", dt.date(2027, 1, 1), True),    # 2 months behind across a year boundary
])
def test_month_headers_bound_the_lag(newest, data_until, ok):
    if ok:
        assert bcc.month_headers([newest], data_until)[0].endswith(newest)
    else:
        with pytest.raises(ValueError):
            bcc.month_headers([newest], data_until)


@pytest.mark.parametrize("bad", ["Marathon", "Decimal", "Ma", "Junee"])
def test_month_names_must_be_exact_abbreviations_or_full_names(bad):
    with pytest.raises(ValueError):
        bcc.month_headers([bad], dt.date(2026, 12, 1))
    with pytest.raises(ValueError):
        bcc.parse_data_until(f"Data up to the end of {bad} 2026")


def test_accumulate_history_refuses_to_drop_a_history_table(tmp_path):
    history = str(tmp_path / "history.xlsx")
    bcc.write_workbook(history, [
        (HA_COUNTS, _frame("HA_Name", {"Fraser": ["1"]}, ["2026 Feb"])),
        (AGE_COUNTS, _frame("Age Group", {"0-18": ["1"]}, ["2026 Feb"])),
    ])
    fresh = [
        (HA_COUNTS, _frame("HA_Name", {"Fraser": ["2"]}, ["2026"])),           # only the yearly shape came back
        (AGE_COUNTS, _frame("Age Group", {"0-18": ["3"]}, ["2026 Mar"])),
    ]
    with pytest.raises(ValueError) as err:
        bcc.accumulate_history(fresh, history)
    assert HA_COUNTS in str(err.value) and AGE_COUNTS not in str(err.value)
    with pytest.raises(ValueError, match="Health Authority of Injury"):
        bcc.accumulate_history(fresh[1:], history)                              # title missing entirely


def test_merge_monthly_is_idempotent():
    previous = _frame("HA_Name", {"Fraser": ["p1", "p2", "p3"], "Old": ["o1", "o2", "o3"]},
                      ["2025 Nov", "2025 Dec", "2026 Jan"])
    fresh = _frame("HA_Name", {"Fraser": ["f1", "f2"], "New": ["n1", "n2"]}, ["2026 Jan", "2026 Feb"])
    once = bcc.merge_monthly(previous, fresh)
    twice = bcc.merge_monthly(previous, once)
    pandas.testing.assert_frame_equal(once, twice)


def test_relayering_the_seed_onto_an_active_version_that_absorbed_it_changes_nothing(tmp_path, monkeypatch):
    seed = str(tmp_path / "seed.xlsx")
    bcc.write_workbook(seed, [(HA_COUNTS, _frame("HA_Name", {"Fraser": ["s1", "s2"], "Gone": ["g1", "g2"]},
                                                 ["2020 Jan", "2025 Apr"]))])
    monkeypatch.setattr(bcc, "SEED_PATH", seed)
    first_dir = tmp_path / "first"
    first_dir.mkdir()
    _patch_dashboard(monkeypatch, dt.date(2026, 5, 29), dt.date(2026, 4, 1), _canned_tables(_months(2025, 4, 13)))
    absorbed = bcc.scrape(_ctx(first_dir)).path                     # no active: seed merged in

    def fetch(key, dest):
        with open(absorbed, "rb") as src, open(dest, "wb") as out:
            out.write(src.read())

    fresh = _canned_tables(_months(2025, 6, 13))
    results = {}
    for name, seed_path in (("with_seed", seed), ("without_seed", str(tmp_path / "missing.xlsx"))):
        monkeypatch.setattr(bcc, "SEED_PATH", seed_path)
        work = tmp_path / name
        work.mkdir()
        _patch_dashboard(monkeypatch, dt.date(2026, 7, 28), dt.date(2026, 6, 1), fresh)
        results[name] = bcc.read_tables(bcc.scrape(_ctx(work, ACTIVE, fetch)).path)
    assert results["with_seed"].keys() == results["without_seed"].keys()
    for key in results["with_seed"]:
        pandas.testing.assert_frame_equal(results["with_seed"][key], results["without_seed"][key])
    assert list(results["with_seed"][(HA_COUNTS, "month")].columns)[1] == "2020 Jan"


def test_scrape_fetches_history_before_scraping_pages(tmp_path, monkeypatch):
    order = []

    def fetch(key, dest):
        order.append("fetch")
        raise RuntimeError("storage down")

    monkeypatch.setattr(bcc, "_dashboard_dates", lambda driver: (dt.date(2026, 7, 28), dt.date(2026, 6, 1)))
    monkeypatch.setattr(bcc, "scrape_pages", lambda *a, **k: order.append("pages") or [])
    with pytest.raises(RuntimeError, match="storage down"):
        bcc.scrape(_ctx(tmp_path, ACTIVE, fetch))
    assert order == ["fetch"]


# ---------------------------------------------------------------- final review fix wave

def _fetch_from(path):
    def fetch(key, dest):
        with open(path, "rb") as src, open(dest, "wb") as out:
            out.write(src.read())
    return fetch


def _drop_row(tables, index, label):
    title, frame = tables[index]
    tables[index] = (title, frame[frame.iloc[:, 0] != label].reset_index(drop=True))
    return tables


def test_complete_canned_scrape_passes_the_contract():
    assert bcc.fresh_problems(_canned_tables(_months(2025, 6, 13))) == []


def test_index_tables_keys_a_scrape_like_read_tables_keys_its_workbook(tmp_path):
    tables = _canned_tables(_months(2025, 6, 13))
    tables[0] = ("Unregulated Drug Deaths by Month\xa0", _frame("Month\xa0", {"January": ["1"]}, ["2025\xa0"]))
    path = str(tmp_path / "book.xlsx")
    bcc.write_workbook(path, tables)
    indexed, read = bcc.index_tables(tables), bcc.read_tables(path)
    assert indexed.keys() == read.keys()
    for key in read:
        assert list(indexed[key].columns) == list(read[key].columns)


def test_a_lost_row_passes_tier1_after_the_merge_so_the_fresh_check_is_needed(tmp_path):
    # The I1 hazard, pure: the merge back-fills a row the fresh scrape lost from stale history.
    previous = str(tmp_path / "prev.xlsx")
    bcc.write_workbook(previous, _canned_tables(_months(2025, 4, 13)))
    fresh = _drop_row(_canned_tables(_months(2025, 6, 13)), 2, "Northern")
    assert any("missing row 'Northern'" in p for p in bcc.fresh_problems(fresh))
    merged = str(tmp_path / "merged.xlsx")
    bcc.write_workbook(merged, bcc.accumulate_history(fresh, previous))
    assert registry.coroners_problems(bcc.read_tables(merged)) == []


def test_scrape_rejects_a_fresh_table_missing_a_row_before_any_merge_or_write(tmp_path, monkeypatch):
    monkeypatch.setattr(bcc, "SEED_PATH", str(tmp_path / "no-seed.xlsx"))
    previous = str(tmp_path / "prev.xlsx")
    bcc.write_workbook(previous, _canned_tables(_months(2025, 4, 13)))
    work = tmp_path / "work"
    work.mkdir()
    fresh = _drop_row(_canned_tables(_months(2025, 6, 13)), 2, "Northern")
    _patch_dashboard(monkeypatch, dt.date(2026, 7, 28), dt.date(2026, 6, 1), fresh)
    merges, writes = [], []
    monkeypatch.setattr(bcc, "accumulate_history", lambda *a, **k: merges.append(a) or a[0])
    monkeypatch.setattr(bcc, "write_workbook", lambda *a, **k: writes.append(a))

    with pytest.raises(ValueError) as err:
        bcc.scrape(_ctx(work, ACTIVE, _fetch_from(previous)))
    assert "before merging history" in str(err.value)
    assert f"month table '{HA_COUNTS}': missing row 'Northern'" in str(err.value)
    assert merges == [] and writes == []
    assert not [f for f in os.listdir(work) if f.endswith(".xlsx")]


def test_lost_history_title_names_the_active_version_and_the_remedy(tmp_path, monkeypatch):
    monkeypatch.setattr(bcc, "SEED_PATH", str(tmp_path / "no-seed.xlsx"))
    previous = str(tmp_path / "prev.xlsx")
    hsda = _frame("HSDA", {"Fraser East": ["1"] * 13}, _months(2025, 4, 13))
    bcc.write_workbook(previous, [*_canned_tables(_months(2025, 4, 13)), (HSDA_COUNTS, hsda)])
    work = tmp_path / "work"
    work.mkdir()
    _patch_dashboard(monkeypatch, dt.date(2026, 7, 28), dt.date(2026, 6, 1), _canned_tables(_months(2025, 6, 13)))
    with pytest.raises(ValueError) as err:
        bcc.scrape(_ctx(work, ACTIVE, _fetch_from(previous)))
    message = str(err.value)
    assert "the active version (scrapes/bc/1.xlsx)" in message and HSDA_COUNTS in message
    assert "MONTHLY_HISTORY_TITLES" in message and "SEED_TABLES" in message
    assert "active.xlsx" not in message                      # not the temp download path


def test_lost_history_title_names_the_committed_seed(tmp_path, monkeypatch):
    seed = str(tmp_path / "seed.xlsx")
    bcc.write_workbook(seed, [(HSDA_COUNTS, _frame("HSDA", {"Fraser East": ["1"]}, ["2020 Jan"]))])
    monkeypatch.setattr(bcc, "SEED_PATH", seed)
    work = tmp_path / "work"
    work.mkdir()
    _patch_dashboard(monkeypatch, dt.date(2026, 7, 28), dt.date(2026, 6, 1), _canned_tables(_months(2025, 6, 13)))
    with pytest.raises(ValueError, match="the committed seed"):
        bcc.scrape(_ctx(work))


def test_merge_monthly_refuses_history_newer_than_the_fresh_table():
    previous = _frame("HA_Name", {"Fraser": ["1", "2"]}, ["2026 May", "2027 Apr"])   # a year-late label
    fresh = _frame("HA_Name", {"Fraser": ["3"]}, ["2026 Jun"])
    with pytest.raises(ValueError, match="2027 Apr"):
        bcc.merge_monthly(previous, fresh)


def test_merge_monthly_accepts_history_ending_with_the_fresh_table():
    previous = _frame("HA_Name", {"Fraser": ["1", "2"]}, ["2026 May", "2026 Jun"])
    fresh = _frame("HA_Name", {"Fraser": ["3"]}, ["2026 Jun"])
    assert bcc.merge_monthly(previous, fresh).values.tolist() == [["Fraser", "1", "3"]]


def test_main_with_history_merges_onto_that_workbook_into_output(tmp_path, monkeypatch, capsys):
    import data_scraping.context as context
    monkeypatch.setattr(context, "_start_driver", lambda download_dir: FakeDriver())
    monkeypatch.setattr(bcc, "SEED_PATH", str(tmp_path / "no-seed.xlsx"))
    history = str(tmp_path / "live.xlsx")
    bcc.write_workbook(history, _canned_tables(_months(2025, 4, 13)))
    _patch_dashboard(monkeypatch, dt.date(2026, 7, 28), dt.date(2026, 6, 1), _canned_tables(_months(2025, 6, 13)))
    monkeypatch.chdir(tmp_path)

    assert bcc.main(["--history", history]) == 0
    out = tmp_path / "output" / "20260728_20260601_bcCoronersReport.xlsx"
    assert list(bcc.read_tables(str(out))[(HA_COUNTS, "month")].columns)[1:] == _months(2025, 4, 15)
    assert os.listdir(tmp_path / "output") == [out.name]     # nothing else (no history/ temp dir)
    printed = capsys.readouterr().out
    assert "FIRST" in printed and "do not Upload" not in printed


def test_main_without_history_warns_not_to_upload(tmp_path, monkeypatch, capsys):
    import data_scraping.context as context
    monkeypatch.setattr(context, "_start_driver", lambda download_dir: FakeDriver())
    monkeypatch.setattr(bcc, "SEED_PATH", str(tmp_path / "no-seed.xlsx"))
    _patch_dashboard(monkeypatch, dt.date(2026, 7, 28), dt.date(2026, 6, 1), _canned_tables(_months(2025, 6, 13)))
    monkeypatch.chdir(tmp_path)
    assert bcc.main([]) == 0
    assert "do not Upload" in capsys.readouterr().out


def test_main_rejects_a_missing_history_file_before_scraping(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(bcc, "scrape", lambda ctx: calls.append(ctx) or ScrapeResult.no_new_data("x"))
    with pytest.raises(SystemExit):
        bcc.main(["--history", str(tmp_path / "missing.xlsx")])
    assert calls == []
