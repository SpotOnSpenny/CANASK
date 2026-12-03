import datetime as dt

import pandas
import pytest

from data_scraping import checks, registry
from data_scraping.contracts import FileContract
from data_scraping.sources import bcCoronersReport as bcc
from tests import scrape_fixtures as fx

D = dt.date
NEW = "https://app.powerbi.com/view?r=NEWKEY"


# --- finding the dashboard from the Coroners' reports page ----------------------------------------

def _page(*links):
    anchors = "".join(f'<li><a href="{href}" target="_blank">{text}</a></li>' for href, text in links)
    return f"<html><body><h2>Statistical reports</h2><ul>{anchors}</ul><script>var x = '{NEW}&quot;';</script></body></html>"


def test_the_dashboard_link_is_read_from_the_reports_page():
    page = _page(("https://www2.gov.bc.ca/assets/guide.pdf", "Guide to Using BCCS Dashboard"),
                 (NEW, "Unregulated Drug Toxicity Deaths (to Sept. 30, 2026)"))
    assert bcc.find_dashboard_url(page) == NEW


def test_link_text_may_be_split_across_tags_and_non_breaking_spaces():
    page = f'<a href="{NEW}"><span>Unregulated\xa0Drug</span> <b>Toxicity Deaths</b></a>'
    assert bcc.find_dashboard_url(page) == NEW


def test_the_same_link_listed_twice_is_still_one_link():
    assert bcc.find_dashboard_url(_page((NEW, "Unregulated Drug Toxicity Deaths"), (NEW, "Unregulated drug deaths"))) == NEW


def test_an_encoded_ampersand_in_the_link_is_decoded():
    page = '<a href="https://app.powerbi.com/view?r=KEY&amp;pageName=p1">Unregulated Drug Toxicity Deaths</a>'
    assert bcc.find_dashboard_url(page) == "https://app.powerbi.com/view?r=KEY&pageName=p1"


def test_another_power_bi_dashboard_on_the_page_is_not_taken():
    page = _page(("https://app.powerbi.com/view?r=OTHER", "Deaths of people experiencing homelessness"))
    with pytest.raises(RuntimeError, match="found 0 .*'Deaths of people experiencing homelessness'"):
        bcc.find_dashboard_url(page)


def test_two_different_candidate_links_are_refused_not_guessed():
    page = _page((NEW, "Unregulated Drug Toxicity Deaths (to Sept. 30, 2026)"),
                 ("https://app.powerbi.com/view?r=OLD", "Unregulated Drug Toxicity Deaths (archive)"))
    with pytest.raises(RuntimeError, match="found 2"):
        bcc.find_dashboard_url(page)


def test_a_page_with_no_power_bi_link_says_so():
    with pytest.raises(RuntimeError, match="Power BI links on the page: none"):
        bcc.find_dashboard_url("<html><a href='/x'>Unregulated Drug Toxicity Deaths</a></html>")


class _Driver:
    def __init__(self, page):
        self.page_source, self.visited = page, []

    def get(self, url):
        self.visited.append(url)


def test_every_scrape_starts_at_the_reports_page_and_follows_its_link():
    driver = _Driver(_page((NEW, "Unregulated Drug Toxicity Deaths (to Sept. 30, 2026)")))
    assert bcc.open_dashboard(driver) == NEW
    assert driver.visited == [bcc.REPORTS_PAGE_URL, NEW]
    assert not hasattr(bcc, "DASHBOARD_URL")              # no hard-coded link to go stale again


def test_no_dashboard_is_opened_when_the_link_cannot_be_found():
    driver = _Driver("<html>maintenance</html>")
    with pytest.raises(RuntimeError, match="found 0"):
        bcc.open_dashboard(driver)
    assert driver.visited == [bcc.REPORTS_PAGE_URL]


# --- the history guard ---------------------------------------------------------------------------

def _months(first, count):
    """count consecutive "YYYY Mon" headers starting at (year, month)."""
    total = first[0] * 12 + first[1] - 1
    return [bcc._month_header((total + n) // 12, (total + n) % 12 + 1) for n in range(count)]


def _table(first, count, rows=("Interior", "Fraser"), label="HA_Name", start=1.0):
    months = _months(first, count)
    data = [[row] + [start + index * 100 + n for n in range(count)] for index, row in enumerate(rows)]
    return pandas.DataFrame(data, columns=[label, *months], dtype=object)


TITLE = bcc.HA_RATES_TITLE
LIVE = {(TITLE, "month"): _table((2025, 4), 13)}                     # Apr 2025 .. Apr 2026


def _fresh(first=(2025, 9), start=50.0, **kw):
    return _table(first, 13, start=start, **kw)                      # Sep 2025 .. Sep 2026, revised values


def test_a_version_compared_with_itself_loses_nothing():
    assert bcc.history_losses(LIVE, LIVE) == []


def test_a_proper_merge_loses_nothing_and_keeps_the_older_months_exactly():
    merged = {(TITLE, "month"): bcc.merge_monthly(LIVE[(TITLE, "month")], _fresh())}
    assert bcc.history_losses(LIVE, merged) == []
    frame = merged[(TITLE, "month")]
    assert list(frame.columns[1:]) == _months((2025, 4), 18)         # Apr 2025 .. Sep 2026
    assert list(frame.iloc[0, 1:6]) == [1.0, 2.0, 3.0, 4.0, 5.0]     # Apr-Aug 2025: history, untouched
    assert frame.iloc[0, 6] == 50.0                                  # Sep 2025: inside the window, fresh wins


def test_a_raw_rolling_window_workbook_is_caught():
    # what an Upload or a manual run without --history hands over: 13 months, the older ones gone
    losses = bcc.history_losses(LIVE, {(TITLE, "month"): _fresh()})
    assert losses == [f"'{TITLE}': 5 month(s) of history missing (2025 Apr to 2025 Aug)"]


def test_a_rewritten_old_month_is_caught():
    frame = bcc.merge_monthly(LIVE[(TITLE, "month")], _fresh())
    frame.iloc[1, 2] = 999                                           # Fraser, May 2025: older than the window
    losses = bcc.history_losses(LIVE, {(TITLE, "month"): frame})
    assert len(losses) == 1 and "1 value(s) changed in months older than" in losses[0]
    assert "Fraser 2025 May: 102.0 -> 999" in losses[0]


def test_a_blanked_old_month_is_caught():
    frame = bcc.merge_monthly(LIVE[(TITLE, "month")], _fresh())
    frame.iloc[0, 1] = None
    assert "Interior 2025 Apr: 1.0 -> None" in bcc.history_losses(LIVE, {(TITLE, "month"): frame})[0]


def test_a_revision_inside_the_rolling_window_is_allowed():
    # the Coroners revise recent months; every month the fresh table shows may change
    merged = {(TITLE, "month"): bcc.merge_monthly(LIVE[(TITLE, "month")], _fresh(start=7000.0))}
    assert bcc.history_losses(LIVE, merged) == []


def test_the_widest_dashboard_window_may_be_revised_without_the_fresh_tables():
    # an Upload or manual file: the guard only knows the widest window any table shows (14 months)
    frame = bcc.merge_monthly(LIVE[(TITLE, "month")], _fresh())      # Apr 2025 .. Sep 2026
    assert bcc.ROLLING_WINDOW_MONTHS == 14
    frame.iloc[0, 5] = 999                                           # Aug 2025: the 14th newest month
    assert bcc.history_losses(LIVE, {(TITLE, "month"): frame}) == []
    frame.iloc[0, 4] = 999                                           # Jul 2025: the 15th
    assert "Interior 2025 Jul" in bcc.history_losses(LIVE, {(TITLE, "month"): frame})[0]


def test_with_the_fresh_tables_the_rule_is_exact():
    # during a scrape the guard knows which months were read off the dashboard: any other month
    # must be untouched, however recent
    fresh = {(TITLE, "month"): _fresh()}                             # the dashboard shows Sep 2025 .. Sep 2026
    frame = bcc.merge_monthly(LIVE[(TITLE, "month")], fresh[(TITLE, "month")])
    assert bcc.history_losses(LIVE, {(TITLE, "month"): frame}, fresh) == []
    frame.iloc[0, 5] = 999                                           # Aug 2025: not on the dashboard
    losses = bcc.history_losses(LIVE, {(TITLE, "month"): frame}, fresh)
    assert losses == [f"'{TITLE}': 1 value(s) changed in months the dashboard no longer shows, "
                      f"e.g. Interior 2025 Aug: 5.0 -> 999"]


def test_a_table_the_dashboard_shows_more_months_of_may_revise_all_of_them():
    # Oct 2026: the age-specific rates table shows 14 months where the others show 13
    wide = pandas.concat([_table((2025, 8), 1, start=60.0), _fresh().iloc[:, 1:]], axis=1)   # Aug 2025 .. Sep 2026
    assert len(wide.columns) - 1 == 14
    merged = {(TITLE, "month"): bcc.merge_monthly(LIVE[(TITLE, "month")], wide)}
    assert merged[(TITLE, "month")].iloc[0, 5] == 60.0               # Aug 2025 revised by the fresh table
    assert bcc.history_losses(LIVE, merged, {(TITLE, "month"): wide}) == []
    assert bcc.history_losses(LIVE, merged) == []


def test_the_same_number_stored_as_text_or_number_is_not_a_change():
    as_text = LIVE[(TITLE, "month")].copy()
    for column in as_text.columns[1:]:
        as_text[column] = as_text[column].map(lambda value: f"{value}\xa0")
    merged = {(TITLE, "month"): bcc.merge_monthly(as_text, _fresh())}
    assert bcc.history_losses(LIVE, merged) == []


def test_a_lost_row_is_caught():
    frame = bcc.merge_monthly(LIVE[(TITLE, "month")], _fresh())
    losses = bcc.history_losses(LIVE, {(TITLE, "month"): frame[frame["HA_Name"] != "Fraser"]})
    assert losses == [f"'{TITLE}': row(s) missing: Fraser"]


def test_a_missing_monthly_table_is_caught():
    assert bcc.history_losses(LIVE, {}) == [f"monthly table '{TITLE}' is missing"]
    assert bcc.history_losses(LIVE, {(TITLE, "year"): _fresh()}) == [f"monthly table '{TITLE}' is missing"]


def test_tables_that_carry_no_monthly_history_are_not_compared():
    old = dict(LIVE)
    old[("Unregulated Drug Deaths by Drug Types Relevant to Death", "year")] = _table((2025, 4), 3)
    old[("Some other monthly table", "month")] = _table((2025, 4), 13)
    merged = {(TITLE, "month"): bcc.merge_monthly(LIVE[(TITLE, "month")], _fresh())}
    assert bcc.history_losses(old, merged) == []


def test_history_longer_than_the_window_stays_frozen_scrape_after_scrape():
    version = LIVE[(TITLE, "month")]
    for step in range(1, 4):                                         # three more monthly scrapes
        fresh = _fresh(first=(2025, 9 + step), start=1000.0 * step)
        merged = bcc.merge_monthly(version, fresh)
        assert bcc.history_losses({(TITLE, "month"): version}, {(TITLE, "month"): merged}) == []
        version = merged
    assert list(version.columns[1:]) == _months((2025, 4), 21)
    assert list(version.iloc[0, 1:6]) == [1.0, 2.0, 3.0, 4.0, 5.0]   # the first version's months, still exact


# --- tier 2 runs the guard for every route into the pipeline ---------------------------------------

def _files(tmp_path):
    old, new = tmp_path / "old.csv", tmp_path / "new.csv"
    fx.write_csv(old, fx.good_rows())
    fx.write_csv(new, fx.good_rows(extra_year="2025"))
    active = checks.ActiveVersion(str(old), D(2024, 12, 31), checks.file_hash(old))
    return active, str(new)


def _spec(compare):
    return fx.fake_spec(contract=FileContract(ext="csv", custom=lambda path: None, compare=compare))


def test_tier2_holds_a_candidate_the_compare_hook_objects_to(tmp_path):
    active, new = _files(tmp_path)
    seen = []
    out = checks.tier2(_spec(lambda old, candidate: seen.append((old, candidate)) or ["5 month(s) of history missing"]),
                       new, D(2025, 12, 31), checks.file_hash(new), active)
    assert out.decision == "hold" and seen == [(active.path, new)]
    assert [(r.check, r.level, r.message) for r in out.results if r.check == "history"] == [
        ("history", "fail", "5 month(s) of history missing")]


def test_tier2_passes_a_candidate_that_loses_nothing(tmp_path):
    active, new = _files(tmp_path)
    out = checks.tier2(_spec(lambda old, candidate: []), new, D(2025, 12, 31), checks.file_hash(new), active)
    assert out.decision == "ok" and ("history", "pass") in [(r.check, r.level) for r in out.results]


def test_tier2_holds_when_the_comparison_itself_fails(tmp_path):
    # could not compare = could not rule a loss out
    active, new = _files(tmp_path)

    def broken(old, candidate):
        raise ValueError("unreadable workbook")
    out = checks.tier2(_spec(broken), new, D(2025, 12, 31), checks.file_hash(new), active)
    assert out.decision == "hold"
    assert any("could not compare with the active version: unreadable workbook" in r.message for r in out.results)


def test_tier2_skips_the_hook_on_a_first_version_and_on_identical_content(tmp_path):
    active, new = _files(tmp_path)
    spec = _spec(lambda old, candidate: pytest.fail("nothing to compare"))
    assert checks.tier2(spec, new, D(2025, 12, 31), checks.file_hash(new), None).decision == "ok"
    assert checks.tier2(spec, active.path, active.data_until, active.content_hash, active).decision == "no_new_data"


def test_sources_without_a_hook_are_unaffected(tmp_path):
    active, new = _files(tmp_path)
    out = checks.tier2(fx.fake_spec(), new, D(2025, 12, 31), checks.file_hash(new), active)
    assert out.decision == "ok" and not any(r.check == "history" for r in out.results)


def test_bc_coroners_is_wired_to_the_history_guard(tmp_path):
    contract = registry.get_source("bcCoronersReport").contract
    assert contract.compare is registry._coroners_history_compare
    old, raw = tmp_path / "old.xlsx", tmp_path / "raw.xlsx"
    bcc.write_workbook(str(old), [(TITLE, LIVE[(TITLE, "month")])])
    bcc.write_workbook(str(raw), [(TITLE, _fresh())])
    assert contract.compare(str(old), str(old)) == []
    assert contract.compare(str(old), str(raw)) == [f"'{TITLE}': 5 month(s) of history missing (2025 Apr to 2025 Aug)"]
