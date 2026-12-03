"""Pure parts of the one-off BC Coroners monthly-history seed script (the browser walk itself is run
by hand and is not exercised here)."""
import importlib
import sys

import pandas
import pytest

from data_scraping.sources import bcCoronersReport as bcc
from data_scraping.sources import bc_coroners_history_seed as seed

HA_COUNTS = "Unregulated Drug Deaths by Health Authority of Injury"
HA_RATES = "Unregulated Drug Death Rates per 100,000 by Health Authority of Injury"
AGE_COUNTS = "Unregulated Drug Deaths by Age Group"
AGE_RATES = "Age-Specific Unregulated Drug Death Rates per 100,000"
BY_MONTH = "Unregulated Drug Deaths by Month"
HAS = ["Interior", "Fraser", "Vancouver Coastal", "Island", "Northern", "British Columbia"]
MONTH_NAMES = ["January", "February", "March", "April", "May", "June", "July", "August", "September",
               "October", "November", "December"]
MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")


def _span(start, count):
    """[(year, month)] for `count` consecutive months from (year, month) `start`."""
    year, month = start
    out = []
    for _ in range(count):
        out.append((year, month))
        month += 1
        if month == 13:
            year, month = year + 1, 1
    return out


def _value(series, year, month):
    """A deterministic per-(series, month) count; British Columbia is the sum of the HAs."""
    if series == "British Columbia":
        return sum(_value(s, year, month) for s in HAS[:-1])
    return (HAS.index(series) + 1) * 10 + month + (year - 2015)


def _ha_records(periods, series=HAS):
    return [(y, m, s, str(_value(s, y, m))) for (y, m) in periods for s in series]


def _table1(periods):
    """A Table 1 ("by Month") frame -- month-name rows x year columns -- holding the BC totals for
    `periods` and NBSP blanks elsewhere, as read_tables returns it."""
    years = sorted({y for y, _ in periods})
    rows = []
    for month in range(1, 13):
        rows.append([MONTH_NAMES[month - 1],
                     *(str(_value("British Columbia", y, month)) if (y, month) in periods else "\xa0"
                       for y in years)])
    rows.append(["Total", *("9999" for _ in years)])
    return pandas.DataFrame(rows, columns=["Month", *(str(y) for y in years)], dtype=object)


def _age_one(age, year, month):
    return "1"


def _reference(periods, recent=13, age_rows=("0-18", "19-29"), age_value=_age_one):
    """{(title, grain): frame} like read_tables() of an active workbook: Table 1 plus the four
    13-month monthly tables, holding the same values _charts() plots (HA tables: _value; age
    tables: age_value) so the seed agrees with them on the months they share."""
    last = periods[-recent:]
    headers = [f"{y} {MONTHS[m - 1]}" for y, m in last]
    ha = pandas.DataFrame([[s, *(str(_value(s, y, m)) for y, m in last)] for s in HAS],
                          columns=["HA_Name", *headers], dtype=object)
    ages = list(age_rows)
    age = pandas.DataFrame([[a, *(age_value(a, y, m) for y, m in last)] for a in ages],
                           columns=["Age Group", *headers], dtype=object)
    return {(BY_MONTH, "year"): _table1(periods),
            (HA_COUNTS, "month"): ha, (HA_RATES, "month"): ha,
            (AGE_COUNTS, "month"): age, (AGE_RATES, "month"): age}


# ---------------------------------------------------------------- seed table identity

def test_seed_tables_are_monthly_history_titles():
    assert {title for title, _ in seed.SEED_TABLES.values()} <= bcc.MONTHLY_HISTORY_TITLES
    assert len(seed.SEED_TABLES) == 4


@pytest.mark.parametrize("page, chart_title, expected", [
    ("ha", "Unregulated Drug Deaths by Health Authority of Injury", (HA_COUNTS, "HA_Name")),
    ("ha", "Unregulated Drug Death RATES per 100,000 by HA", (HA_RATES, "HA_Name")),
    ("age", "Unregulated drug deaths by age group and month", (AGE_COUNTS, "Age Group")),
    ("age", "Age-Specific Unregulated Drug Death Rates per 100,000", (AGE_RATES, "Age Group")),
])
def test_seed_table_for_maps_page_and_title(page, chart_title, expected):
    assert seed.seed_table_for(page, chart_title) == expected


def test_seed_table_for_rejects_unknown_page():
    with pytest.raises(ValueError):
        seed.seed_table_for("hsda", "anything")


# ---------------------------------------------------------------- grid -> records

def test_grid_records_from_year_comma_month_labels():
    header = ["Year, Month\xa0", "Interior\xa0", "British Columbia\xa0"]
    rows = [["2024, December", "5", "50"], ["2025, January", "\xa0", "60"], ["Total", "99", "999"]]
    assert seed.grid_records(header, rows) == [
        (2024, 12, "Interior", "5"), (2024, 12, "British Columbia", "50"),
        (2025, 1, "Interior", "\xa0"), (2025, 1, "British Columbia", "60"),
    ]


def test_grid_records_from_year_group_rows():
    # The drill-hierarchy layout: a year row with blank cells, then bare month rows under it.
    header = ["Year", "Fraser"]
    rows = [["2024", "\xa0"], ["November", "3"], ["December", "4"], ["2025", "\xa0"], ["January", "7"]]
    assert seed.grid_records(header, rows) == [
        (2024, 11, "Fraser", "3"), (2024, 12, "Fraser", "4"), (2025, 1, "Fraser", "7")]


@pytest.mark.parametrize("label, expected", [
    ("2024 May", (2024, 5)), ("May 2024", (2024, 5)), ("2024-05", (2024, 5)),
    ("2024-05-01 00:00:00", (2024, 5)), ("2024,\xa0Sept", (2024, 9)),
])
def test_grid_records_period_label_forms(label, expected):
    assert seed.grid_records(["Period", "Fraser"], [[label, "1"]]) == [(*expected, "Fraser", "1")]


def test_grid_records_month_before_any_year_is_an_error():
    with pytest.raises(ValueError, match="no year"):
        seed.grid_records(["Year", "Fraser"], [["May", "1"]])


def test_grid_records_rejects_an_unparseable_label():
    with pytest.raises(ValueError, match="Marathon"):
        seed.grid_records(["Year", "Fraser"], [["2024 Marathon", "1"]])


def test_grid_records_rejects_a_row_of_the_wrong_width():
    with pytest.raises(ValueError, match="2 values"):
        seed.grid_records(["Year, Month", "Fraser"], [["2024, May", "1", "2"]])


def test_export_records_from_a_long_summarised_export():
    frame = pandas.DataFrame({"Year": [2024, 2024], "Month": ["December", "December"],
                              "HA_Name": ["Fraser", "Island"], "Deaths": [174.0, 2.5]})
    assert seed.export_records(frame) == [(2024, 12, "Fraser", "174"), (2024, 12, "Island", "2.5")]


def test_export_records_needs_period_series_and_value_columns():
    with pytest.raises(ValueError):
        seed.export_records(pandas.DataFrame({"Period": ["2024 May"], "Deaths": [1]}))


# ---------------------------------------------------------------- pivot

def test_pivot_orders_months_across_a_year_boundary():
    records = [(2025, 2, "Fraser", "3"), (2024, 11, "Fraser", "1"), (2025, 1, "Fraser", "2"),
               (2024, 12, "Fraser", "9")]
    frame = seed.pivot_monthly(records, "HA_Name")
    assert list(frame.columns) == ["HA_Name", "2024 Nov", "2024 Dec", "2025 Jan", "2025 Feb"]
    assert frame.iloc[0].tolist() == ["Fraser", "1", "9", "2", "3"]


def test_pivot_rows_follow_row_order_then_first_seen_and_fill_blanks():
    records = [(2025, 1, "Zeta", "1"), (2025, 1, "Fraser", "2"), (2025, 2, "Interior", "3")]
    frame = seed.pivot_monthly(records, "HA_Name", row_order=["Interior", "Fraser", "Absent"])
    assert frame["HA_Name"].tolist() == ["Interior", "Fraser", "Zeta"]
    assert frame.iloc[0].tolist() == ["Interior", seed.BLANK, "3"]
    assert frame.iloc[1].tolist() == ["Fraser", "2", seed.BLANK]


def test_pivot_rejects_conflicting_duplicates_and_keeps_identical_ones():
    assert seed.pivot_monthly([(2025, 1, "Fraser", "2"), (2025, 1, "Fraser", "2")], "HA_Name").shape == (1, 2)
    with pytest.raises(ValueError, match="2025 Jan"):
        seed.pivot_monthly([(2025, 1, "Fraser", "2"), (2025, 1, "Fraser", "3")], "HA_Name")


# ---------------------------------------------------------------- virtualised grid accumulation

class Snapshots:
    """An iterable of grid snapshots that records how many were pulled (one per scroll)."""

    def __init__(self, snapshots):
        self.snapshots = snapshots
        self.pulled = 0

    def __iter__(self):
        for snapshot in self.snapshots:
            self.pulled += 1
            yield snapshot


def _rows(*indexes):
    return [(i, [f"row{i}", str(i)]) for i in indexes]


def test_accumulate_stops_after_three_unchanged_scrolls():
    snaps = Snapshots([_rows(1, 2, 3), _rows(2, 3, 4), _rows(4, 5), _rows(5), _rows(5), _rows(5),
                       _rows(6)])   # row 6 is past the stop and must never be read
    rows = seed.accumulate_rows(snaps)
    assert rows == [[f"row{i}", str(i)] for i in range(1, 6)]
    assert snaps.pulled == 6


def test_accumulate_patience_resets_when_a_scroll_adds_rows():
    snaps = Snapshots([_rows(1), _rows(1), _rows(1), _rows(2), _rows(2), _rows(2), _rows(2)])
    assert [r[0] for r in seed.accumulate_rows(snaps)] == ["row1", "row2"]
    assert snaps.pulled == 7


def test_accumulate_sorts_integer_row_indexes():
    snaps = [[(5, ["e"]), (3, ["c"])], [(1, ["a"]), (4, ["d"])], [], [], []]
    assert seed.accumulate_rows(snaps) == [["a"], ["c"], ["d"], ["e"]]


def test_accumulate_keeps_first_seen_order_for_label_keys():
    snaps = [[("2024, May", ["2024, May", "1"])], [("2024, June", ["2024, June", "2"])], [], [], []]
    assert [r[0] for r in seed.accumulate_rows(snaps)] == ["2024, May", "2024, June"]


def test_accumulate_rejects_a_key_seen_with_different_cells():
    # e.g. a hierarchy's bare "May" rows keyed by label: 2024 May and 2025 May collide.
    snaps = [[("May", ["May", "1"])], [("May", ["May", "2"])], [], [], []]
    with pytest.raises(ValueError, match="May"):
        seed.accumulate_rows(snaps)


def test_accumulate_raises_when_scrolling_never_settles():
    with pytest.raises(RuntimeError):
        seed.accumulate_rows([_rows(1), _rows(2), _rows(3)])


def test_snapshot_rows_keys_by_rowindex_else_label():
    raw = [
        {"index": "1", "headers": [], "cells": []},                              # column-header row
        {"index": "2", "headers": ["2024,\xa0May"], "cells": ["1", "\xa0"]},
        {"index": None, "headers": ["2024", "June"], "cells": ["2", "3"]},
    ]
    assert seed.snapshot_rows(raw) == [(2, ["2024, May", "1", "\xa0"]), ("2024 June", ["2024 June", "2", "3"])]


# ---------------------------------------------------------------- Table 1 cross-check

def _ha_frame(periods, series=HAS):
    return seed.pivot_monthly(_ha_records(periods, series), "HA_Name", row_order=HAS)


def test_cross_check_passes_when_bc_matches_table1():
    periods = _span((2015, 1), 136)       # Jan 2015 .. Apr 2026, the shape of the real Table 1
    assert seed.cross_check(_ha_frame(periods), _table1(periods)) == []


def test_cross_check_reports_a_differing_month():
    periods = _span((2023, 1), 24)
    frame = _ha_frame(periods)
    frame.loc[frame["HA_Name"] == "British Columbia", "2024 Mar"] = "1"
    problems = seed.cross_check(frame, _table1(periods))
    assert len(problems) == 1 and "2024 Mar" in problems[0]


def test_cross_check_reports_a_month_missing_inside_the_seed_span():
    # A row the grid scroll skipped: Table 1 has 2024 Mar but the seed jumps Feb -> Apr.
    periods = _span((2023, 1), 24)
    frame = _ha_frame([p for p in periods if p != (2024, 3)])
    problems = seed.cross_check(frame, _table1(periods))
    assert len(problems) == 1 and "2024 Mar" in problems[0]


def test_cross_check_ignores_table1_months_outside_the_seed_span():
    periods = _span((2015, 1), 136)
    assert seed.cross_check(_ha_frame(periods[-30:]), _table1(periods)) == []


def test_cross_check_normalises_numbers_and_blanks():
    frame = pandas.DataFrame([["British Columbia", "1,234", "\xa0", "7"]],
                             columns=["HA_Name", "2024 Jan", "2024 Feb", "2024 Mar"], dtype=object)
    table1 = pandas.DataFrame([["January", 1234.0], ["February", None], ["March", "7.0"]],
                              columns=["Month", "2024"], dtype=object)
    assert seed.cross_check(frame, table1) == []


def test_cross_check_requires_the_bc_row():
    periods = _span((2024, 1), 12)
    problems = seed.cross_check(_ha_frame(periods, HAS[:-1]), _table1(periods))
    assert len(problems) == 1 and "British Columbia" in problems[0]


def test_cross_check_requires_an_overlap():
    problems = seed.cross_check(_ha_frame(_span((2030, 1), 3)), _table1(_span((2024, 1), 12)))
    assert len(problems) == 1 and "overlap" in problems[0]


def test_cross_check_on_another_row_label():
    frame = pandas.DataFrame([["Total", "5"]], columns=["Age Group", "2024 Jan"], dtype=object)
    table1 = pandas.DataFrame([["January", "6"]], columns=["Month", "2024"], dtype=object)
    assert "2024 Jan" in seed.cross_check(frame, table1, row="Total")[0]


# ---------------------------------------------------------------- build + validate

def _charts(periods):
    age_records = [(y, m, a, "1") for (y, m) in periods for a in ("0-18", "19-29")]
    return [
        ("ha", "Unregulated Drug Deaths by HA", _ha_records(periods)),
        ("ha", "Unregulated Drug Death Rates per 100,000 by HA", _ha_records(periods)),
        ("age", "Unregulated Drug Deaths by Age Group", age_records),
        ("age", "Age-Specific Unregulated Drug Death Rates per 100,000", age_records),
    ]


def test_build_seed_uses_exact_titles_headers_and_reference_row_order():
    periods = _span((2024, 11), 4)
    reference = _reference(periods)
    shuffled = [("ha", "Deaths by HA", list(reversed(_ha_records(periods))))]
    tables = seed.build_seed(shuffled, reference)
    assert [title for title, _ in tables] == [HA_COUNTS]
    frame = tables[0][1]
    assert list(frame.columns) == ["HA_Name", "2024 Nov", "2024 Dec", "2025 Jan", "2025 Feb"]
    assert frame["HA_Name"].tolist() == HAS


def test_build_seed_rejects_two_charts_for_one_table():
    periods = _span((2025, 1), 2)
    charts = [("ha", "Deaths A", _ha_records(periods)), ("ha", "Deaths B", _ha_records(periods))]
    with pytest.raises(ValueError, match="Deaths B"):
        seed.build_seed(charts, _reference(periods))


def test_validate_seed_accepts_a_clean_seed():
    periods = _span((2018, 1), 100)
    tables = seed.build_seed(_charts(periods), _reference(periods))
    assert seed.validate_seed(tables, _reference(periods)) == []


def test_validate_seed_flags_gaps_unknown_rows_and_a_missing_table1():
    periods = _span((2018, 1), 40)
    reference = _reference(periods)
    charts = _charts(periods)
    charts[1] = ("ha", charts[1][1], [r for r in charts[1][2] if (r[0], r[1]) != (2019, 6)])   # gap
    charts[2] = ("age", charts[2][1], charts[2][2] + [(2018, 1, "Unknown age", "1")])          # bad row
    problems = seed.validate_seed(seed.build_seed(charts, reference), reference)
    assert any(HA_RATES in p and "2019 Jun" in p for p in problems)
    assert any(AGE_COUNTS in p and "Unknown age" in p for p in problems)

    del reference[(BY_MONTH, "year")]
    problems = seed.validate_seed(seed.build_seed(_charts(periods), reference), reference)
    assert any(BY_MONTH in p for p in problems)


def test_validate_seed_flags_a_seed_that_stops_short_of_the_live_window():
    # A grid scroll that stopped after the first screens: internally consistent and matching Table 1
    # where it overlaps, but leaving a hole between the seed and the current 13 months.
    periods = _span((2018, 1), 100)
    problems = seed.validate_seed(seed.build_seed(_charts(periods[:30]), _reference(periods)), _reference(periods))
    assert len(problems) == 4 and all("gap" in p for p in problems)


def test_validate_seed_accepts_a_seed_ending_the_month_before_the_live_window():
    periods = _span((2018, 1), 100)
    assert seed.validate_seed(seed.build_seed(_charts(periods[:88]), _reference(periods)), _reference(periods)) == []


@pytest.mark.parametrize("missing", range(4))
def test_validate_seed_requires_every_seed_table(missing):
    # e.g. LINE_CHART_XPATH matching only one of a page's two charts: a 3-table seed must not be written.
    periods = _span((2024, 1), 6)
    charts = _charts(periods)
    title = seed.seed_table_for(charts[missing][0], charts[missing][1])[0]
    del charts[missing]
    problems = seed.validate_seed(seed.build_seed(charts, _reference(periods)), _reference(periods))
    assert len(problems) == 1 and title in problems[0] and "no chart" in problems[0]


def test_validate_seed_refuses_an_empty_table():
    periods = _span((2024, 1), 6)
    charts = _charts(periods)
    charts[1] = ("ha", charts[1][1], [])                         # a chart whose grid read zero rows
    problems = seed.validate_seed(seed.build_seed(charts, _reference(periods)), _reference(periods))
    assert len(problems) == 1 and HA_RATES in problems[0] and "no rows" in problems[0]


def test_validate_seed_refuses_a_live_row_the_seed_lacks():
    # A series lost to column virtualisation (or absent from the chart's legend).
    periods = _span((2024, 1), 6)
    charts = _charts(periods)
    charts[1] = ("ha", charts[1][1], [r for r in charts[1][2] if r[2] != "Northern"])
    problems = seed.validate_seed(seed.build_seed(charts, _reference(periods)), _reference(periods))
    assert len(problems) == 1 and HA_RATES in problems[0] and "Northern" in problems[0] and "lacks" in problems[0]


def test_validate_seed_refuses_when_the_ha_counts_bc_row_is_missing():
    periods = _span((2024, 1), 6)
    charts = _charts(periods)
    charts[0] = ("ha", charts[0][1], [r for r in charts[0][2] if r[2] != "British Columbia"])
    problems = seed.validate_seed(seed.build_seed(charts, _reference(periods)), _reference(periods))
    assert any("lacks" in p and "British Columbia" in p for p in problems)
    assert any("no 'British Columbia' row" in p for p in problems)


# ---------------------------------------------------------------- --drop-series

def test_parse_drop_series():
    assert seed.parse_drop_series(f"{AGE_RATES}=80+") == (AGE_RATES, "80+")
    assert seed.parse_drop_series(f" {AGE_RATES}\xa0= 80+ ") == (AGE_RATES, "80+")


@pytest.mark.parametrize("bad", ["80+", f"{AGE_RATES}=", "Unregulated Drug Deaths by HSDA of Injury=Fraser East"])
def test_parse_drop_series_rejects_malformed_or_unseeded(bad):
    with pytest.raises(ValueError):
        seed.parse_drop_series(bad)


def test_drop_series_removes_only_the_named_row():
    periods = _span((2024, 1), 3)
    charts = _charts(periods)
    charts[3] = ("age", charts[3][1], charts[3][2] + [(y, m, "80+", "0.2") for y, m in periods])
    tables = seed.drop_series(seed.build_seed(charts, _reference(periods)), [(AGE_RATES, "80+")])
    by_title = dict(tables)
    assert by_title[AGE_RATES]["Age Group"].tolist() == ["0-18", "19-29"]
    assert by_title[AGE_COUNTS]["Age Group"].tolist() == ["0-18", "19-29"]
    assert seed.validate_seed(tables, _reference(periods)) == []


def test_drop_series_that_matches_nothing_is_an_error():
    periods = _span((2024, 1), 3)
    with pytest.raises(ValueError, match="80\\+"):
        seed.drop_series(seed.build_seed(_charts(periods), _reference(periods)), [(AGE_RATES, "80+")])


# ---------------------------------------------------------------- page check

def test_check_page_accepts_the_expected_tables():
    seed.check_page("ha", [f"{HA_RATES}\xa0", HA_COUNTS, "something else"])
    seed.check_page("bc", [BY_MONTH])


def test_check_page_fails_fast_on_the_wrong_page():
    with pytest.raises(RuntimeError, match="age page"):
        seed.check_page("age", ["Unregulated Drug Deaths by Sex"])


def test_validate_seed_cross_checks_an_age_total_row_when_present():
    periods = _span((2024, 1), 6)
    charts = _charts(periods)
    charts[2] = ("age", charts[2][1], charts[2][2] + [(y, m, "Total", "1") for y, m in periods])
    charts[3] = ("age", charts[3][1], charts[3][2] + [(y, m, "Total", "1") for y, m in periods])
    reference = _reference(periods, age_rows=("0-18", "19-29", "Total"))
    problems = seed.validate_seed(seed.build_seed(charts, reference), reference)
    assert problems and all(AGE_COUNTS in p and "Total" in p for p in problems)


# ---------------------------------------------------------------- write + round trip

def test_write_seed_round_trips_through_read_tables(tmp_path):
    periods = _span((2015, 1), 136)
    tables = seed.build_seed(_charts(periods), _reference(periods))
    path = tmp_path / "seeds" / "history.xlsx"           # parent directory is created
    seed.write_seed(str(path), tables)

    read = bcc.read_tables(str(path))
    assert set(read) == {(HA_COUNTS, "month"), (HA_RATES, "month"), (AGE_COUNTS, "month"), (AGE_RATES, "month")}
    ha = read[(HA_COUNTS, "month")]
    assert list(ha.columns) == ["HA_Name", *(f"{y} {MONTHS[m - 1]}" for y, m in periods)]
    assert ha["HA_Name"].tolist() == HAS
    assert ha.iloc[5]["2025 Apr"] == str(_value("British Columbia", 2025, 4))
    assert list(read[(AGE_COUNTS, "month")].columns)[0] == "Age Group"


def test_seed_extends_a_fresh_13_month_scrape_through_accumulate_history(tmp_path):
    periods = _span((2015, 1), 136)
    path = str(tmp_path / "seed.xlsx")
    seed.write_seed(path, seed.build_seed(_charts(periods), _reference(periods)))
    fresh_headers = [f"{y} {MONTHS[m - 1]}" for y, m in periods[-13:]]
    fresh = pandas.DataFrame([[s, *("0" for _ in fresh_headers)] for s in HAS],
                             columns=["HA_Name", *fresh_headers], dtype=object)
    # A real scrape carries all four seeded tables (accumulate_history refuses to drop one).
    scrape = [(title, fresh) for title, _ in seed.SEED_TABLES.values()]
    merged = dict(bcc.accumulate_history(scrape, path))[HA_COUNTS]
    assert len(merged.columns) == 1 + 136
    assert merged.iloc[0]["2015 Jan"] == str(_value("Interior", 2015, 1))
    assert merged.iloc[0]["2026 Apr"] == "0"                 # the fresh scrape wins on overlap


# ---------------------------------------------------------------- main (browser walk stubbed)

def _stub_collect(monkeypatch, charts, live_reference=None):
    calls = []

    def collect(download_dir):
        calls.append(download_dir)
        return charts, live_reference or {}
    monkeypatch.setattr(seed, "collect_from_dashboard", collect)
    return calls


def test_main_writes_the_seed_and_says_where(tmp_path, monkeypatch, capsys):
    periods = _span((2018, 1), 100)
    active = str(tmp_path / "active.xlsx")
    reference = _reference(periods)
    bcc.write_workbook(active, [(title, frame) for (title, _), frame in reference.items()])
    _stub_collect(monkeypatch, _charts(periods))
    out = tmp_path / "out" / "seed.xlsx"

    assert seed.main(["--active", active, "--out", str(out)]) == 0
    assert out.exists()
    assert str(out) in capsys.readouterr().out
    assert set(bcc.read_tables(str(out))) == {(t, "month") for t, _ in seed.SEED_TABLES.values()}


def test_main_refuses_to_write_on_a_cross_check_mismatch(tmp_path, monkeypatch, capsys):
    periods = _span((2018, 1), 100)
    charts = _charts(periods)
    charts[0] = ("ha", charts[0][1], [(y, m, s, "0" if (s, y, m) == ("British Columbia", 2020, 5) else v)
                                      for y, m, s, v in charts[0][2]])
    _stub_collect(monkeypatch, charts, live_reference=_reference(periods))
    out = tmp_path / "seed.xlsx"

    assert seed.main(["--out", str(out)]) == 1                # no --active: the live reference is used
    assert not out.exists()
    printed = capsys.readouterr().out
    assert "2020 May" in printed and "not written" in printed.lower()


def test_main_drop_series_turns_a_refusal_into_a_write(tmp_path, monkeypatch, capsys):
    periods = _span((2018, 1), 100)
    charts = _charts(periods)
    charts[3] = ("age", charts[3][1], charts[3][2] + [(y, m, "80+", "0.2") for y, m in periods])
    _stub_collect(monkeypatch, charts, live_reference=_reference(periods))
    out = tmp_path / "seed.xlsx"

    assert seed.main(["--out", str(out)]) == 1 and not out.exists()
    assert "80+" in capsys.readouterr().out
    assert seed.main(["--out", str(out), "--drop-series", f"{AGE_RATES}=80+"]) == 0
    assert bcc.read_tables(str(out))[(AGE_RATES, "month")]["Age Group"].tolist() == ["0-18", "19-29"]


def test_main_rejects_a_malformed_drop_series_before_the_browser(monkeypatch):
    calls = _stub_collect(monkeypatch, [])
    with pytest.raises(SystemExit):
        seed.main(["--drop-series", "no equals sign"])
    assert calls == []


def test_main_reads_the_active_workbook_before_opening_the_browser(tmp_path, monkeypatch):
    calls = _stub_collect(monkeypatch, [])
    with pytest.raises(FileNotFoundError):
        seed.main(["--active", str(tmp_path / "missing.xlsx"), "--out", str(tmp_path / "s.xlsx")])
    assert calls == []


def test_module_imports_without_selenium_or_bs4(monkeypatch):
    for name in ("selenium", "bs4"):
        monkeypatch.setitem(sys.modules, name, None)
    monkeypatch.delitem(sys.modules, "data_scraping.sources.bc_coroners_history_seed")
    module = importlib.import_module("data_scraping.sources.bc_coroners_history_seed")
    assert callable(module.main) and callable(module.pivot_monthly)


# ---------------------------------------------------------------- final review fix wave

AGE_ROWS = ("0-18", "19-29", "80+")


def _age_split(age, year, month):
    """Age counts that sum to the month's BC total; "80+" is blank (the dashboard's zero) in odd months."""
    bc = _value("British Columbia", year, month)
    if age == "0-18":
        return "3"
    if age == "80+":
        return seed.BLANK if month % 2 else "2"
    if age == "Total":
        return str(bc)
    return str(bc - 3 - (0 if month % 2 else 2))


def _total_charts(periods, lose=None):
    """_charts() with the age deaths chart split as _age_split (no "Total" series, like the real chart);
    `lose` = (age, year, month) blanks one cell, as a misread grid row would."""
    charts = _charts(periods)
    records = [(y, m, a, seed.BLANK if (a, y, m) == lose else _age_split(a, y, m)) for (y, m) in periods
               for a in AGE_ROWS]
    charts[2] = ("age", charts[2][1], records)
    charts[3] = ("age", charts[3][1], [(y, m, a, "1") for (y, m) in periods for a in AGE_ROWS])
    return charts


def _total_reference(periods):
    reference = _reference(periods, age_rows=(*AGE_ROWS, "Total"), age_value=_age_split)
    rates = reference[(AGE_RATES, "month")]
    reference[(AGE_RATES, "month")] = rates[rates["Age Group"] != "Total"].assign(
        **{c: "1" for c in rates.columns[1:]}).reset_index(drop=True)
    return reference


def test_derive_age_total_sums_the_age_series_with_blanks_as_zero():
    periods = _span((2018, 1), 100)
    reference = _total_reference(periods)
    tables = seed.derive_age_total(seed.build_seed(_total_charts(periods), reference), reference)
    age = dict(tables)[AGE_COUNTS]
    assert age["Age Group"].tolist() == [*AGE_ROWS, "Total"]
    total = age.iloc[-1]
    assert total["2019 Mar"] == str(_value("British Columbia", 2019, 3))      # 80+ blank that month
    assert total["2019 Apr"] == str(_value("British Columbia", 2019, 4))
    assert seed.validate_seed(tables, reference) == []


def test_without_the_derived_total_the_real_shaped_seed_is_refused():
    # The real age chart has no "Total" series; validate_seed alone (no derivation) must refuse.
    periods = _span((2018, 1), 100)
    reference = _total_reference(periods)
    problems = seed.validate_seed(seed.build_seed(_total_charts(periods), reference), reference)
    assert len(problems) == 1 and "lacks" in problems[0] and "'Total'" in problems[0]


def test_a_derived_total_that_disagrees_with_table1_is_refused():
    # A misread age cell (blanked) makes the derived Total fall short of Table 1 for that month.
    periods = _span((2018, 1), 100)
    reference = _total_reference(periods)
    charts = _total_charts(periods, lose=("19-29", 2020, 6))
    tables = seed.derive_age_total(seed.build_seed(charts, reference), reference)
    problems = seed.validate_seed(tables, reference)
    assert len(problems) == 1 and AGE_COUNTS in problems[0] and "'Total' 2020 Jun" in problems[0]


def test_derive_age_total_needs_every_age_row():
    periods = _span((2024, 1), 6)
    reference = _total_reference(periods)
    charts = _total_charts(periods)
    charts[2] = ("age", charts[2][1], [r for r in charts[2][2] if r[2] != "80+"])
    tables = seed.derive_age_total(seed.build_seed(charts, reference), reference)
    assert "Total" not in dict(tables)[AGE_COUNTS]["Age Group"].tolist()
    problems = seed.validate_seed(tables, reference)
    assert any("lacks" in p and "'80+'" in p and "'Total'" in p for p in problems)
    allowed = {(AGE_COUNTS, "80+"), (AGE_COUNTS, "Total")}
    assert seed.validate_seed(tables, reference, allowed) == []


def test_derive_age_total_leaves_a_charted_total_alone():
    periods = _span((2024, 1), 3)
    reference = _reference(periods, age_rows=("0-18", "19-29", "Total"))
    charts = _charts(periods)
    charts[2] = ("age", charts[2][1], charts[2][2] + [(y, m, "Total", "9") for y, m in periods])
    tables = seed.derive_age_total(seed.build_seed(charts, reference), reference)
    age = dict(tables)[AGE_COUNTS]
    assert age["Age Group"].tolist() == ["0-18", "19-29", "Total"] and age.iloc[-1, 1] == "9"


def test_allow_missing_accepts_a_live_only_row():
    periods = _span((2024, 1), 6)
    charts = _charts(periods)
    charts[1] = ("ha", charts[1][1], [r for r in charts[1][2] if r[2] != "Northern"])
    tables = seed.build_seed(charts, _reference(periods))
    assert seed.validate_seed(tables, _reference(periods)) != []
    assert seed.validate_seed(tables, _reference(periods), {(HA_RATES, "Northern")}) == []


def test_allow_missing_a_row_the_live_table_lacks_is_an_error():
    periods = _span((2024, 1), 6)
    tables = seed.build_seed(_charts(periods), _reference(periods))
    problems = seed.validate_seed(tables, _reference(periods), {(HA_RATES, "Nothern")})
    assert len(problems) == 1 and "Nothern" in problems[0] and "--allow-missing" in problems[0]


def test_merging_a_seed_without_an_allowed_row_starts_its_history_at_the_live_window(tmp_path):
    periods = _span((2024, 1), 20)
    charts = _charts(periods)
    charts[1] = ("ha", charts[1][1], [r for r in charts[1][2] if r[2] != "Northern"])
    path = str(tmp_path / "seed.xlsx")
    seed.write_seed(path, seed.build_seed(charts, _reference(periods)))
    reference = _reference(periods)
    live = reference[(HA_RATES, "month")]
    scrape = [(title, reference[(title, "month")]) for title, _ in seed.SEED_TABLES.values()]
    merged = dict(bcc.accumulate_history(scrape, path))[HA_RATES]
    northern = merged[merged["HA_Name"] == "Northern"].iloc[0]
    assert northern["2024 Jan"] is None and northern[live.columns[1]] == live.iloc[4, 1]


def test_main_allow_missing_turns_a_refusal_into_a_write(tmp_path, monkeypatch, capsys):
    periods = _span((2018, 1), 100)
    charts = _charts(periods)
    charts[1] = ("ha", charts[1][1], [r for r in charts[1][2] if r[2] != "Northern"])
    _stub_collect(monkeypatch, charts, live_reference=_reference(periods))
    out = tmp_path / "seed.xlsx"
    assert seed.main(["--out", str(out)]) == 1 and not out.exists()
    assert seed.main(["--out", str(out), "--allow-missing", f"{HA_RATES}=Northern"]) == 0
    assert "Northern" in capsys.readouterr().out


def test_main_derives_the_age_total(tmp_path, monkeypatch, capsys):
    periods = _span((2018, 1), 100)
    _stub_collect(monkeypatch, _total_charts(periods), live_reference=_total_reference(periods))
    out = tmp_path / "seed.xlsx"
    assert seed.main(["--out", str(out)]) == 0
    assert "Derived 'Total'" in capsys.readouterr().out
    assert bcc.read_tables(str(out))[(AGE_COUNTS, "month")]["Age Group"].tolist()[-1] == "Total"


def test_main_rejects_a_malformed_allow_missing_before_the_browser(monkeypatch):
    calls = _stub_collect(monkeypatch, [])
    with pytest.raises(SystemExit):
        seed.main(["--allow-missing", f"{BY_MONTH}=January"])
    assert calls == []


def test_validate_seed_refuses_a_count_differing_from_the_13_month_table():
    periods = _span((2018, 1), 100)
    charts = _charts(periods)
    charts[0] = ("ha", charts[0][1], [(y, m, s, str(int(v) + 1) if (s, y, m) == ("Fraser", 2025, 9) else v)
                                      for y, m, s, v in charts[0][2]])
    problems = seed.validate_seed(seed.build_seed(charts, _reference(periods)), _reference(periods))
    assert len(problems) == 1 and HA_COUNTS in problems[0] and "'Fraser' 2025 Sep" in problems[0]
    assert "exact" in problems[0]


@pytest.mark.parametrize("transform, ok", [
    (lambda v: v, True), (lambda v: v + 0.04, True), (lambda v: v - 0.05, True),
    (lambda v: v + 0.06, False), (lambda v: v * 12, False),        # 12x: an annualised series
])
def test_validate_seed_compares_rates_within_tolerance(transform, ok):
    # Rates within +-0.05 of the 13-month table pass (display rounding); anything further does not.
    periods = _span((2018, 1), 100)
    charts = _charts(periods)
    charts[1] = ("ha", charts[1][1], [(y, m, s, f"{transform(float(v)):.2f}") for y, m, s, v in charts[1][2]])
    problems = seed.validate_seed(seed.build_seed(charts, _reference(periods)), _reference(periods))
    if ok:
        assert problems == []
    else:
        assert len(problems) == 1 and HA_RATES in problems[0] and "rates" in problems[0]


def test_seed_tables_reuse_the_scraper_titles():
    assert {title for title, _ in seed.SEED_TABLES.values()} == {
        bcc.HA_COUNTS_TITLE, bcc.HA_RATES_TITLE, bcc.AGE_COUNTS_TITLE, bcc.AGE_RATES_TITLE}
    assert seed.RATE_TITLES == {bcc.HA_RATES_TITLE, bcc.AGE_RATES_TITLE}
