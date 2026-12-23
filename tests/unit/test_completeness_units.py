"""Which periods are incomplete (data_viz/completeness.py). The cases are the real sources: what
each one's "data up until" means differs, and the rule has to be right for all of them."""
import datetime as dt

import pytest

from data_viz.completeness import (containing_periods, last_complete_month, last_month_of, parse_until,
                                   partial_periods)


class TestParseUntil:
    def test_a_full_date(self):
        assert parse_until("June 14, 2026") == (dt.date(2026, 6, 14), True)

    def test_a_month_is_read_as_its_last_day(self):
        assert parse_until("February, 2026") == (dt.date(2026, 2, 28), False)

    @pytest.mark.parametrize("text", [None, "", "20260614", "soon", "2026"])
    def test_anything_else_is_unknown(self, text):
        assert parse_until(text) is None


def test_last_month_of_each_kind_of_period():
    assert last_month_of("2026") == (2026, 12)
    assert last_month_of("2026-Q2") == (2026, 6)
    assert last_month_of("2026-04") == (2026, 4)
    assert last_month_of("2025-2026") is None and last_month_of(None) is None


def test_a_month_sits_inside_its_quarter_and_year():
    assert containing_periods("2026-08") == ["2026-Q3", "2026"]
    assert containing_periods("2026-Q1") == ["2026"]
    assert containing_periods("2026") == []


class TestSourcesWithMonthlyFacts:
    def test_bc_coroners_first_of_the_last_month_means_that_month_is_in(self):
        # "September 01, 2026" = data to the end of September. The cleaner only emits a quarter
        # when its three months are in, so Q3 is complete; the year is not.
        keys = ["2025", "2026", "2026-Q2", "2026-Q3", "2026-08", "2026-09"]
        assert partial_periods(keys, "2026-09", "September 01, 2026") == ["2026"]

    def test_bccsu_a_date_inside_the_month_means_the_month_is_part_way(self):
        # Last visit June 14: June, its quarter and the year are all still filling up.
        keys = ["2025", "2026", "2026-Q1", "2026-Q2", "2026-05", "2026-06"]
        assert partial_periods(keys, "2026-06", "June 14, 2026") == ["2026", "2026-06", "2026-Q2"]
        assert last_complete_month("2026-06", parse_until("June 14, 2026")) == (2026, 5)

    def test_drug_checking_the_last_day_of_the_month_means_the_month_is_in(self):
        keys = ["2026-07", "2026-08", "2026-09"]
        # No yearly or quarterly facts, but the treemap adds months into years in the browser.
        assert partial_periods(keys, "2026-09", "September 30, 2026") == ["2026"]

    def test_a_january_part_way_through_reaches_back_into_the_old_year(self):
        assert last_complete_month("2026-01", parse_until("January 10, 2026")) == (2025, 12)
        assert partial_periods(["2025", "2026-01"], "2026-01", "January 10, 2026") == ["2026", "2026-01", "2026-Q1"]

    def test_december_in_closes_the_year(self):
        assert partial_periods(["2025", "2025-Q4", "2025-12"], "2025-12", "December 01, 2025") == []

    def test_the_date_is_not_needed_when_there_are_months(self):
        assert partial_periods(["2026", "2026-Q3"], "2026-08", None) == ["2026", "2026-Q3"]

    def test_a_yearly_chart_of_a_monthly_source_uses_the_sources_months(self):
        # e.g. BC's deaths-by-sex line: yearly facts only, but the same workbook's monthly tables
        # say where the year stands.
        assert partial_periods(["2024", "2025", "2026"], "2026-09", None) == ["2026"]


class TestSourcesWithYearlyFactsOnly:
    def test_health_infobase_the_day_after_the_first_quarter(self):
        assert partial_periods(["2024", "2025", "2026"], None, "April 01, 2026") == ["2026"]

    def test_odprn_a_month_without_a_day(self):
        assert partial_periods(["2025", "2026"], None, "February, 2026") == ["2026"]

    def test_saskatchewan_a_publication_date(self):
        assert partial_periods(["2025", "2026"], None, "June 01, 2026") == ["2026"]

    def test_nova_scotia_no_facts_for_the_new_year_nothing_to_mark(self):
        assert partial_periods(["2024", "2025"], None, "April 01, 2026") == []

    @pytest.mark.parametrize("until", ["December 31, 2025", "January 01, 2026", "December, 2025"])
    def test_a_year_is_complete_once_the_date_reaches_its_end(self, until):
        assert partial_periods(["2024", "2025"], None, until) == []

    def test_no_date_nothing_is_marked(self):
        assert partial_periods(["2025", "2026"], None, None) == []
        assert partial_periods(["2025", "2026"], None, "not a date") == []


def test_keys_that_are_not_periods_are_ignored():
    assert partial_periods(["2021-2025", "", None, "2026"], None, "April 01, 2026") == ["2026"]
