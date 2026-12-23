import datetime as dt

import pytest

from data_scraping.context import ScrapeResult

UNTIL, SCRAPED = dt.date(2026, 9, 1), dt.date(2026, 10, 27)


class TestScrapeResult:
    """What a scraper hands back is checked where it is built: a result missing its file or a date
    used to fail later, in the archive's key, as a TypeError logged as the scrape failing."""

    def test_new_data_carries_its_file_and_both_dates(self):
        result = ScrapeResult.new_data("/work/file.xlsx", UNTIL, SCRAPED)
        assert (result.kind, result.path, result.data_until, result.scraped_on) == (
            "new_data", "/work/file.xlsx", UNTIL, SCRAPED)

    def test_a_datetime_counts_as_a_date(self):
        assert ScrapeResult.new_data("/work/file.csv", dt.datetime(2026, 9, 1), SCRAPED).kind == "new_data"

    def test_no_new_data_needs_only_its_reason(self):
        result = ScrapeResult.no_new_data("unchanged since Oct 27")
        assert (result.kind, result.reason, result.path) == ("no_new_data", "unchanged since Oct 27", None)

    @pytest.mark.parametrize("kind", ["new", "NEW_DATA", "", None])
    def test_an_unknown_kind_is_refused(self, kind):
        with pytest.raises(ValueError, match="unknown ScrapeResult kind"):
            ScrapeResult(kind)

    @pytest.mark.parametrize("path", [None, ""])
    def test_new_data_without_a_file_is_refused(self, path):
        with pytest.raises(ValueError, match="needs the path"):
            ScrapeResult.new_data(path, UNTIL, SCRAPED)

    @pytest.mark.parametrize("until, scraped, field", [
        (None, SCRAPED, "data_until"), (UNTIL, None, "scraped_on"),
        ("2026-09-01", SCRAPED, "data_until"), (UNTIL, "20261027", "scraped_on"),
    ])
    def test_new_data_without_a_real_date_is_refused(self, until, scraped, field):
        with pytest.raises(ValueError, match=f"needs {field} as a date"):
            ScrapeResult.new_data("/work/file.xlsx", until, scraped)

    def test_the_bare_constructor_is_checked_too(self):
        with pytest.raises(ValueError, match="needs the path"):
            ScrapeResult("new_data")
