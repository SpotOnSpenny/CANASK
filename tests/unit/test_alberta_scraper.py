"""The Alberta substance use surveillance source (data_scraping/sources/abSubstanceSurveillance.py),
run against a stand-in site that serves the real report definition (tests/sasva_site.py)."""
import datetime as dt
import logging

import pytest

from data_scraping.context import ActiveMeta, ScrapeContext
from data_scraping.scraping_utilities import sasva, workbook
from data_scraping.sources import abSubstanceSurveillance as ab
from tests.sasva_site import CONTENT, URL, FakeSite, offers, ref, sas_result

PROMPTS = {p.element: p for chart in sasva.Definition(CONTENT).charts for p in chart.prompts}
BY_QUERY = {p.query: p for p in PROMPTS.values()}
CHART_OF = {chart.query: chart for chart in sasva.Definition(CONTENT).charts}
TIME, GEO, DRUG, ZONE = (PROMPTS[e] for e in ("ve27860", "ve48596", "ve8417", "ve8408"))
DEATHS = "ve11772"
DEATH_COLUMNS = [("Year", ref("dd11769", "bi9784"), "number"), ("Time Period", ref("dd11769", "bi25423"), "text"),
                 ("Deaths (counts)", ref("dd11769", "bi8281"), "number")]
MONTHLY = [(2025.0, "Dec", 100.0), (2026.0, "Jul", 93.0), (2026.0, "Aug", 68.0)]


def dashboard(loaded="2026-11-29T14:35:51.099Z", drugs=("Any opioid", "Any substance"), monthly=MONTHLY, counts_loaded=None):
    """Every dropdown offers one value "A" and every chart answers one row, except the deaths
    overview page, which looks like the real one."""
    def answer(query, expressions):
        for prompt, values in ((TIME, ["Month", "Year"]), (GEO, ["Alberta"]), (DRUG, list(drugs)), (ZONE, ["Alberta"])):
            if query == prompt.query:
                return offers(prompt, values)
        if query == "dd11769":
            by_month = f"eq(${{{TIME.item}}},'Month')" in expressions
            return sas_result(DEATH_COLUMNS, list(monthly) if by_month else [(2026.0, "Jan to Aug", 600.0)],
                              modified=counts_loaded or loaded)
        if query in BY_QUERY:
            return offers(BY_QUERY[query], ["A"])
        # Like the real charts, one with a dropdown that opens unset shows that dropdown's field.
        unset = [p for p in CHART_OF[query].prompts if not p.required]
        return sas_result([(p.column, ref(query, p.item), "text") for p in unset] + [("N", "x", "number")],
                          [("A",) * len(unset) + (1.0,)], modified=loaded)
    return answer


@pytest.fixture(autouse=True)
def no_waiting(monkeypatch):
    monkeypatch.setattr(sasva.time, "sleep", lambda seconds: None)


@pytest.fixture
def site(monkeypatch):
    site = FakeSite(dashboard())
    opened, real_open = [], sasva.open_report

    def open_report(url):
        opened.append(url)
        return real_open(URL, session=site)
    monkeypatch.setattr(ab.sasva, "open_report", open_report)
    site.opened = opened
    return site


def _ctx(tmp_path, seen_on=None):
    active = ActiveMeta(dt.date(2026, 7, 1), seen_on, "scrapes/k") if seen_on else None
    return ScrapeContext(str(tmp_path), active, logging.getLogger("test.alberta"))


def _chart_queries(site):
    queries = {chart.query for chart in sasva.Definition(CONTENT).charts}
    return [job for job in site.jobs if job["query"] in queries]


class TestAnythingNew:
    def test_a_first_run_pulls_everything(self, site, tmp_path):
        result = ab.scrape(_ctx(tmp_path))
        assert result.kind == "new_data" and site.opened == [ab.URL]

    def test_nothing_newer_than_what_was_seen_is_no_new_data_after_a_short_look(self, site, tmp_path):
        result = ab.scrape(_ctx(tmp_path, seen_on=dt.date(2026, 12, 17)))      # the day the report was last edited
        assert result.kind == "no_new_data" and "2026-12-17" in result.reason
        assert len(_chart_queries(site)) == 17      # one per source table, not one per combination

    def test_a_report_edited_since_is_new(self, site, tmp_path):
        result = ab.scrape(_ctx(tmp_path, seen_on=dt.date(2026, 12, 16)))
        assert result.kind == "new_data" and result.scraped_on == dt.date(2026, 12, 17)

    def test_a_table_loaded_since_is_new(self, site, tmp_path):
        site.answer = dashboard(loaded="2026-12-20T09:00:00.000Z")
        result = ab.scrape(_ctx(tmp_path, seen_on=dt.date(2026, 12, 17)))
        assert result.kind == "new_data" and result.scraped_on == dt.date(2026, 12, 20)

    def test_the_day_of_a_change_is_albertas_day_not_utcs(self, site, tmp_path):
        # 05:30 UTC on the 18th is 22:30 on the 17th in Alberta: an evening load must not be filed
        # under the next day, or a fix made the next morning would look already seen.
        site.answer = dashboard(loaded="2026-12-18T05:30:00.000Z")
        result = ab.scrape(_ctx(tmp_path, seen_on=dt.date(2026, 12, 16)))
        assert result.kind == "new_data" and result.scraped_on == dt.date(2026, 12, 17)

    def test_a_change_the_morning_after_an_evening_load_is_new(self, site, tmp_path):
        site.answer = dashboard(loaded="2026-12-18T17:00:00.000Z")      # 10:00 on the 18th in Alberta
        result = ab.scrape(_ctx(tmp_path, seen_on=dt.date(2026, 12, 17)))
        assert result.kind == "new_data" and result.scraped_on == dt.date(2026, 12, 18)

    def test_a_table_that_gives_no_load_date_is_an_error(self, site, tmp_path):
        site.answer = dashboard(loaded=None)
        with pytest.raises(RuntimeError, match="no load date"):
            ab.scrape(_ctx(tmp_path, seen_on=dt.date(2026, 12, 17)))


class TestATableReloadedWhileItIsRead:
    def test_the_pull_is_thrown_away(self, site, tmp_path):
        # The first look reads the deaths table's load time from the rates chart; a quarter of an
        # hour later the counts chart answers from a newer load. The file would mix the two and be
        # stamped with the older date, so the newer load would look already seen.
        site.answer = dashboard(counts_loaded="2026-12-22T15:00:00.000Z")
        with pytest.raises(RuntimeError, match="1.DEATHS OVERVIEW.*reloaded"):
            ab.scrape(_ctx(tmp_path))
        assert list(tmp_path.iterdir()) == []


class TestTheWorkbook:
    def test_it_is_named_the_pipelines_way_and_dated_from_the_monthly_deaths(self, site, tmp_path):
        result = ab.scrape(_ctx(tmp_path))
        assert result.data_until == dt.date(2026, 8, 1)
        assert result.path == str(tmp_path / "20261217_20260801_abSubstanceSurveillance.xlsx")

    def test_one_sheet_per_chart_plus_an_index(self, site, tmp_path):
        sheets = workbook.read_workbook(ab.scrape(_ctx(tmp_path)).path)
        assert len(sheets) == 44 and list(sheets)[0] == "index"
        columns, rows = sheets[ab.sheet_name(DEATHS)]
        assert columns == ("Time", "Geo", "Drug group", "Zone", "Year", "Time Period", "Deaths (counts)")
        assert ("Month", "Alberta", "Any substance", "Alberta", 2026, "Aug", 68) in rows
        assert ("Year", "Alberta", "Any opioid", "Alberta", 2026, "Jan to Aug", 600) in rows

    def test_the_index_describes_each_sheet_and_carries_no_date(self, site, tmp_path):
        columns, rows = workbook.read_workbook(ab.scrape(_ctx(tmp_path)).path)["index"]
        assert columns == ("sheet", "element", "page", "title", "source_table", "dropdowns", "fractions", "rows")
        assert (ab.sheet_name(DEATHS), DEATHS, "Acute substance deaths overview", "Counts of drug poisoning deaths by month",
                "1.DEATHS OVERVIEW", "Time; Geo; Drug group; Zone", None, 8) in rows
        assert len(rows) == 43
        assert not any("2026-11-29" in str(cell) or "2026-12-17" in str(cell) for row in rows for cell in row)

    def test_the_same_dashboard_gives_the_same_bytes(self, site, tmp_path):
        first = ab.scrape(_ctx(tmp_path / "a"))
        second = ab.scrape(_ctx(tmp_path / "b"))
        assert open(first.path, "rb").read() == open(second.path, "rb").read()

    def test_a_table_reloaded_with_the_same_data_gives_the_same_bytes(self, site, tmp_path):
        first = ab.scrape(_ctx(tmp_path / "a"))
        site.answer = dashboard(loaded="2026-12-20T09:00:00.000Z")
        second = ab.scrape(_ctx(tmp_path / "b"))
        assert second.scraped_on == dt.date(2026, 12, 20)
        assert open(first.path, "rb").read() == open(second.path, "rb").read()


class TestPercentages:
    def test_the_index_names_the_columns_that_hold_a_percentage_as_a_fraction(self, site, tmp_path):
        # The service answers 85.2% as 0.852 and says so only in the column's format.
        real = site.answer

        def answer(query, expressions):
            result = real(query, expressions)
            if query == "dd11769":
                result["variables"][2]["format"] = "PERCENT12.1"
            return result
        site.answer = answer
        columns, rows = workbook.read_workbook(ab.scrape(_ctx(tmp_path)).path)["index"]
        fractions = {row[0]: row[columns.index("fractions")] for row in rows}
        assert fractions[ab.sheet_name(DEATHS)] == "Deaths (counts)"
        assert all(value is None for name, value in fractions.items() if name != ab.sheet_name(DEATHS))


class TestProgressInTheWorkerLog:
    def test_one_line_per_chart_as_it_is_read(self, site, tmp_path, caplog):
        # A full pull is a quarter of an hour: the worker's log must show where it has got to.
        with caplog.at_level(logging.INFO, logger="test.alberta"):
            ab.scrape(_ctx(tmp_path))
        progress = [r.getMessage() for r in caplog.records if " of 43: " in r.getMessage()]
        assert len(progress) == 43
        assert progress[0].startswith("abSubstanceSurveillance: 1 of 43: odp_clients_2018, ")
        assert progress[-1].startswith("abSubstanceSurveillance: 43 of 43: scs_adverse_events_vs_visits, ")
        counts = next(line for line in progress if ": deaths_counts, " in line)
        assert "8 rows" in counts and "requests so far" in counts

    def test_a_look_that_finds_nothing_new_says_so_in_one_line(self, site, tmp_path, caplog):
        with caplog.at_level(logging.INFO, logger="test.alberta"):
            ab.scrape(_ctx(tmp_path, seen_on=dt.date(2026, 12, 17)))
        lines = [r.getMessage() for r in caplog.records]
        assert not any(" of 43: " in line for line in lines)
        assert any("nothing new" in line and "50 requests" in line for line in lines)


class TestSheetNames:
    def test_a_chart_nobody_named_is_collected_under_its_own_id_and_reported(self, site, tmp_path, monkeypatch, caplog):
        monkeypatch.setattr(ab, "SHEETS", {"deaths_counts": ab.Sheet(DEATHS, {}, 1)})
        with caplog.at_level(logging.WARNING, logger="test.alberta"):
            sheets = workbook.read_workbook(ab.scrape(_ctx(tmp_path)).path)
        assert "deaths_counts" in sheets and "ve8448" in sheets and len(sheets) == 44
        assert "ve8448" in caplog.text and "deaths_counts" not in caplog.text

    def test_a_named_chart_that_is_gone_refuses_the_file(self, site, tmp_path, monkeypatch):
        monkeypatch.setattr(ab, "SHEETS", {"deaths_counts": ab.Sheet(DEATHS, {}, 1), "retired": ab.Sheet("ve99999", {}, 1)})
        with pytest.raises(ValueError, match="retired.*ve99999"):
            ab.scrape(_ctx(tmp_path))
        assert list(tmp_path.iterdir()) == []

    def test_the_names_fit_a_workbook(self):
        names = list(ab.SHEETS)
        assert all(0 < len(name) <= 31 for name in names) and "index" not in names
        assert len({name.lower() for name in names}) == len(names)
        elements = [sheet.element for sheet in ab.SHEETS.values()]
        assert len(set(elements)) == len(elements)


class TestDataUntil:
    def test_it_is_the_first_day_of_the_newest_month_of_provincial_deaths(self, site, tmp_path):
        site.answer = dashboard(monthly=[(2026.0, "Sep", 5.0), (2026.0, "Aug", 68.0), (2025.0, "Dec", 100.0)])
        assert ab.scrape(_ctx(tmp_path)).data_until == dt.date(2026, 9, 1)

    def test_a_month_with_no_figure_yet_does_not_count(self, site, tmp_path):
        site.answer = dashboard(monthly=[(2026.0, "Sep", None), (2026.0, "Aug", 68.0)])
        assert ab.scrape(_ctx(tmp_path)).data_until == dt.date(2026, 8, 1)

    def test_without_that_series_the_file_is_refused(self, site, tmp_path):
        site.answer = dashboard(drugs=("Any opioid",))
        with pytest.raises(ValueError, match="Any substance"):
            ab.scrape(_ctx(tmp_path))

    def test_a_month_it_cannot_read_is_an_error(self, site, tmp_path):
        site.answer = dashboard(monthly=[(2026.0, "Sept", 68.0)])
        with pytest.raises(ValueError, match="Sept"):
            ab.scrape(_ctx(tmp_path))


class TestTheRegistry:
    def _spec(self):
        from data_scraping import registry
        return registry, registry.get_source("abSubstanceSurveillance")

    def test_the_source_is_registered_with_this_scraper(self):
        registry, spec = self._spec()
        assert ab.KEY == spec.key and registry.resolve_scrape(spec) is ab.scrape
        assert spec in registry.automated_sources() and spec.kind == "v1"
        assert spec.time_limit >= 1800      # a full pull is thousands of small requests, one at a time

    def test_the_contract_is_the_sources_own_list_of_sheets(self):
        _, spec = self._spec()
        sheets = spec.contract.sheets
        assert spec.contract.ext == "xlsx" and set(sheets) == {"index", *ab.SHEETS}
        for name, sheet in ab.SHEETS.items():
            assert sheets[name].required == sheet.columns and sheets[name].min_rows == sheet.min_rows
        assert sheets["index"].min_rows == len(ab.SHEETS) == 43
        assert set(sheets["index"].required) == set(ab.INDEX_COLUMNS)

    def test_every_sheet_says_what_it_must_hold(self):
        for name, sheet in ab.SHEETS.items():
            assert sheet.columns and set(sheet.columns.values()) <= {"text", "number"}, name
            assert sheet.min_rows >= 1, name

    def test_no_chart_reads_it_yet_so_publishing_rebuilds_nothing(self):
        from data_viz import generate_visuals as gv
        assert gv.targets_for_source("abSubstanceSurveillance") == []
