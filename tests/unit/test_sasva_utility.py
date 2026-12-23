"""The SAS Visual Analytics reader (data_scraping/scraping_utilities/sasva.py). No network: the
report definition is the real one saved on 2026-12-21 (tests/fixtures/sasva_alberta_definition.json)
and sasva_alberta_page_requests.json is what the real page sent for every chart and dropdown when
each of its 14 tabs was opened once in a browser (default choices)."""
import copy
import dataclasses
import datetime as dt
import subprocess
import sys

import pytest

from data_scraping.scraping_utilities import sasva
UTC = dt.timezone.utc
EDITED = dt.datetime(2026, 12, 17, 20, 57, 9, tzinfo=UTC)                  # the fixture's dateModified
LOADED = dt.datetime(2026, 11, 29, 14, 35, 51, 99000, tzinfo=UTC)        # sas_result's default tableDateModified

from tests.sasva_site import BASE, URL, FakeResponse, FakeSite, load, offers, ref, sas_result

CONTENT = load("sasva_alberta_definition.json")
PAGE_REQUESTS = load("sasva_alberta_page_requests.json")
DEATHS_COUNTS = "ve11772"      # "Counts of drug poisoning deaths by month" on the deaths overview page


@pytest.fixture(scope="module")
def definition():
    return sasva.Definition(CONTENT)


def _chart(definition, element):
    return next(chart for chart in definition.charts if chart.element == element)


def _edited(change):
    content = copy.deepcopy(CONTENT)
    change(content)
    return content


def _element(content, name):
    return next(e for e in content["visualElements"] if e["name"] == name)


class TestDefinition:
    def test_every_placed_chart_is_found_once(self, definition):
        kinds = [chart.kind for chart in definition.charts]
        assert (kinds.count("Graph"), kinds.count("Table"), kinds.count("Crosstab")) == (41, 1, 1)
        assert len({chart.element for chart in definition.charts}) == 43

    def test_a_chart_knows_its_page_title_and_source_table(self, definition):
        chart = _chart(definition, DEATHS_COUNTS)
        assert chart.page == "Acute substance deaths overview"
        assert chart.title == "Counts of drug poisoning deaths by month"
        assert chart.table == "1.DEATHS OVERVIEW"
        assert chart.query == "dd11769"

    def test_the_crosstab_names_its_query_under_another_key(self, definition):
        chart = _chart(definition, "ve2145")
        assert (chart.kind, chart.query, chart.table) == ("Crosstab", "dd2142", "11. NALOXONE SITES")
        assert chart.prompts == ()

    def test_the_report_knows_when_it_was_last_edited(self, definition):
        assert definition.modified == EDITED      # the moment, not a day: whose day it is is the caller's to say

    def test_an_automatic_page_cascades_in_the_order_the_report_stores(self, definition):
        chart = _chart(definition, DEATHS_COUNTS)
        assert [p.column for p in chart.prompts] == ["Time", "Geo", "Drug group", "Zone"]
        assert [p.item for p in chart.prompts] == ["bi8287", "bi9675", "bi8282", "bi8289"]
        zone = chart.prompts[-1]
        assert zone.required and zone.after == tuple(p.element for p in chart.prompts[:3])

    def test_an_explicit_page_links_only_what_its_interactions_name(self, definition):
        filtered, unfiltered = _chart(definition, "ve1272"), _chart(definition, "ve1297")
        assert [p.column for p in filtered.prompts] == ["Event type"]
        assert unfiltered.prompts == ()

    def test_an_optional_dropdown_is_marked(self, definition):
        chart = _chart(definition, "ve12515")      # EMS responses by week
        assert {p.column: p.required for p in chart.prompts} == {"Level": True, "Location": False, "Year": False}

    def test_a_chart_is_walked_with_each_dropdown_after_the_ones_that_filter_it(self, definition):
        chart = _chart(definition, "ve28041")      # EMS by municipality: links listed Location first
        assert [p.column for p in chart.prompts] == ["Location", "TIME", "COUNT_TYPE", "Level"]
        walked = [p.column for p in chart.cascade()]
        assert walked.index("Level") < walked.index("Location") and sorted(walked) == sorted(p.column for p in chart.prompts)

    def test_a_grouped_item_takes_its_own_label(self, definition):
        chart = _chart(definition, "ve13891")      # location of opioid deaths
        assert [p.column for p in chart.prompts] == ["Geography", "Location"]


class TestTheModelAgreesWithTheRealPage:
    """The pinned test: for every query the real page sent, the model names the same dropdown
    filters in the same order."""

    def test_every_chart_on_the_page_was_recorded(self, definition):
        recorded = {r["query"] for r in PAGE_REQUESTS}
        assert {chart.query for chart in definition.charts} <= recorded

    @pytest.mark.parametrize("recorded", PAGE_REQUESTS, ids=lambda r: r["query"])
    def test_same_filters_in_the_same_order(self, definition, recorded):
        sent = [item for item, _ in recorded["filters"]]
        charts = [c for c in definition.charts if c.query == recorded["query"]]
        if charts:
            # At the page's default choices an optional dropdown is unset, so it sends no filter.
            assert [p.item for p in charts[0].prompts if p.required] == sent
            return
        by_element = {p.element: p for chart in definition.charts for p in chart.prompts}
        prompt = next(p for p in by_element.values() if p.query == recorded["query"])
        assert [by_element[e].item for e in prompt.after if by_element[e].required] == sent


class TestWhatTheReaderDoesNotUnderstand:
    """A dashboard change the reader cannot read must stop the run, never thin the file quietly."""

    def _refused(self, change, match):
        with pytest.raises(sasva.NotUnderstood, match=match):
            sasva.Definition(_edited(change))

    def test_a_dropdown_that_is_not_single_select(self):
        self._refused(lambda c: _element(c, "ve8417")["promptVisual"].update({"@element": "List"}), "ve8417")

    def test_a_chart_with_two_queries(self):
        self._refused(lambda c: _element(c, DEATHS_COUNTS)["dataList"].append("dd11757"), DEATHS_COUNTS)

    def test_an_interaction_that_is_not_a_filter(self):
        def change(content):
            link = next(i for i in content["interactions"]
                        if any(r["ref"] == "ve1272" and r["purpose"] == "target" for r in i["elementReferenceList"])
                        and any(r["ref"] == "ve10617" for r in i["elementReferenceList"]))
            link["type"] = "brush"
        self._refused(change, "ve1272")

    def test_an_automatic_page_whose_stored_order_misses_a_dropdown(self):
        def change(content):
            state = next(s for s in content["sasReportState"]["view"]["sections"] if "ve8417" in s["autoInteractionSelectionOrderList"])
            state["autoInteractionSelectionOrderList"].remove("ve8417")
        self._refused(change, "ve8417")

    def test_another_kind_of_automatic_page(self):
        def change(content):
            page = next(s for s in content["view"]["sections"] if s["label"] == "Community Naloxone program")
            page["autoInteractionMode"] = "twoWayFilter"
        self._refused(change, "Community Naloxone program")

    def test_a_placed_element_of_an_unknown_kind(self):
        self._refused(lambda c: _element(c, DEATHS_COUNTS).update({"@element": "Gauge"}), DEATHS_COUNTS)

    def test_a_placed_element_that_carries_data_under_an_unknown_key(self):
        def change(content):
            element = _element(content, "ve2145")
            element["dataSet"] = element.pop("data")
        self._refused(change, "ve2145")

    def test_a_chart_whose_dropdown_depends_on_one_the_chart_is_not_linked_to(self):
        def change(content):       # unlink the Level dropdown from the weekly EMS chart, keep Level -> Location
            content["interactions"] = [
                i for i in content["interactions"]
                if not ({r["ref"] for r in i["elementReferenceList"]} == {"ve12786", "ve12515"})]
        self._refused(change, "ve12515")


@pytest.fixture(autouse=True)
def no_waiting(monkeypatch):
    waits = []
    monkeypatch.setattr(sasva.time, "sleep", waits.append)
    return waits


def _open(answer=None, content=CONTENT):
    site = FakeSite(answer, content)
    return sasva.open_report(URL, session=site), site


def _prompts(definition):
    return {p.element: p for chart in definition.charts for p in chart.prompts}


class TestOpeningAReport:
    def test_signs_in_reads_the_definition_and_takes_a_token(self):
        report, site = _open()
        assert [(method, url) for method, url, _ in site.calls] == [
            ("GET", URL), ("GET", BASE + "/reports/reports/abc-123/content"),
            ("GET", BASE + "/reportData/"), ("POST", BASE + "/reportData/executors")]
        assert site.calls[1][2]["headers"]["Accept"] == "application/vnd.sas.report.content+json"
        assert site.calls[3][2]["headers"]["X-CSRF-TOKEN"] == "token-1"
        assert len(report.charts) == 43 and report.modified == EDITED

    def test_it_names_itself_as_a_browser_style_client_with_no_contact_details(self):
        # The site sends a client whose name does not start "Mozilla" a 401 asking for an API token;
        # a browser-style one is taken through the guest sign-in. (Seen live 2026-12-22.)
        _, site = _open()
        assert site.headers["User-Agent"] == sasva.USER_AGENT
        assert sasva.USER_AGENT.startswith("Mozilla/5.0 (compatible; ")
        assert "@" not in sasva.USER_AGENT and "http" not in sasva.USER_AGENT

    def test_a_link_that_is_not_a_report_link_is_refused(self):
        with pytest.raises(RuntimeError, match="reportUri"):
            sasva.open_report("https://health.example/SASVisualAnalytics/", session=FakeSite())

    def test_a_site_that_does_not_answer_is_an_error(self):
        site = FakeSite()
        site.get = lambda url, **kwargs: FakeResponse(status=503)
        with pytest.raises(RuntimeError, match="503"):
            sasva.open_report(URL, session=site)


class TestTheRequestIsThePagesOwn:
    """Every request the reader builds is compared with what the real page sent for the same choices."""

    @pytest.mark.parametrize("recorded", PAGE_REQUESTS, ids=lambda r: r["query"])
    def test_same_query_fields_filters_and_groupings(self, recorded):
        report, site = _open()
        by_item = {}
        for prompt in _prompts(report.definition).values():
            by_item.setdefault(prompt.item, prompt)
        filters = tuple((by_item[item], value) for item, value in recorded["filters"])
        sasva._ask(report, recorded["query"], filters)
        body = site.jobs[-1]["body"]
        query, source = body["dataDefinitions"][0], body["dataSources"][0]
        assert site.jobs[-1]["expressions"] == recorded["expressions"]
        assert [item["name"] for item in query["businessItems"]] == recorded["query_items"]
        assert "status" not in query
        assert sorted(item["name"] for item in source["businessItemFolder"]["items"]) == recorded["source_items"]
        assert sorted(g["name"] for g in body.get("groupings", [])) == recorded["groupings"]
        assert ("groupings" in body) == bool(recorded["groupings"])
        assert len(body["customSorts"]) == recorded["custom_sorts"]
        assert ("expressions" in body["sasReportState"]["data"]["queryRequests"][0]) == bool(recorded["filters"])

    def test_how_a_query_is_posted(self):
        report, site = _open()
        sasva._ask(report, "dd11769", ())
        sasva._ask(report, "dd11769", ())
        first, second = site.jobs
        assert first["headers"]["Content-Type"] == "application/vnd.sas.report.query+json"
        assert first["headers"]["X-CSRF-TOKEN"] == "token-1"
        assert first["params"]["executorId"] == "executor-1" and first["params"]["dataDefinitions"] == "dd11769"
        assert first["params"]["jobId"] != second["params"]["jobId"]
        assert report.requests == 6      # four to open, two queries

    def test_a_whole_number_is_written_bare_and_text_quoted(self):
        report, site = _open()
        prompts = _prompts(report.definition)
        year, drug = prompts["ve8576"], prompts["ve8584"]      # age and sex page
        sasva._ask(report, "dd8551", ((year, 2026.0), (drug, "Any opioid")))
        assert site.jobs[-1]["expressions"] == [f"eq(${{{year.item}}},2026)", f"eq(${{{drug.item}}},'Any opioid')"]

    @pytest.mark.parametrize("value", [12.5, float("nan"), float("inf"), "St. Paul's", "back\\slash", None, True, ["a"]])
    def test_a_value_that_cannot_be_written_safely_is_refused_and_nothing_is_sent(self, value):
        report, site = _open()
        drug = _prompts(report.definition)["ve8417"]
        with pytest.raises(sasva.NotUnderstood, match="ve8417"):
            sasva._ask(report, "dd11769", ((drug, value),))
        assert site.jobs == []

    def test_the_reader_waits_between_queries(self, no_waiting):
        report, _ = _open()
        sasva._ask(report, "dd11769", ())
        sasva._ask(report, "dd11769", ())
        assert no_waiting == [sasva.PAUSE_SECONDS, sasva.PAUSE_SECONDS]

    def test_a_run_that_asks_too_much_is_stopped(self, monkeypatch):
        monkeypatch.setattr(sasva, "MAX_REQUESTS", 5)
        report, site = _open()
        sasva._ask(report, "dd11769", ())
        with pytest.raises(RuntimeError, match="5 requests"):
            sasva._ask(report, "dd11769", ())
        assert len(site.jobs) == 1


class TestReadingAnAnswer:
    VARIABLES = [("Year", "bi11766", "number"), ("Time Period", "bi27953", "text"), ("Deaths (counts)", "bi11776", "number")]

    def _answer(self, rows, **kwargs):
        report, _ = _open(lambda query, expressions: sas_result(self.VARIABLES, rows, **kwargs))
        return sasva._ask(report, "dd11769", ())

    def test_text_comes_from_the_string_table_and_whole_numbers_lose_their_point(self):
        answer = self._answer([(2016.0, "Jan", 40.0), (2016.0, "Feb", 12.5)])
        assert answer.columns == ("Year", "Time Period", "Deaths (counts)")
        assert answer.rows == [(2016, "Jan", 40), (2016, "Feb", 12.5)]
        assert [type(v) for v in answer.rows[0]] == [int, str, int]

    def test_each_column_knows_the_field_it_shows(self):
        assert self._answer([(2016.0, "Jan", 40.0)]).items == ("bi9784", "bi25423", "bi8281")

    def test_a_missing_value_stays_missing(self):
        assert self._answer([(2016.0, None, None)]).rows == [(2016, None, None)]

    def test_an_answer_with_no_rows(self):
        answer = self._answer([])
        assert answer.rows == [] and answer.columns == ("Year", "Time Period", "Deaths (counts)")

    def test_it_carries_the_day_the_table_was_loaded(self):
        assert self._answer([(2016.0, "Jan", 40.0)]).table_modified == LOADED

    def test_a_cut_off_answer_says_so(self):
        assert self._answer([(2016.0, "Jan", 40.0)], available=5).truncated is True
        assert self._answer([(2016.0, "Jan", 40.0)]).truncated is False

    def test_a_query_the_service_could_not_run_is_an_error_though_it_answers_201(self):
        with pytest.raises(sasva.QueryFailed, match="dd11769.*An error occurred"):
            self._answer([], status="failure")

    def test_an_answer_with_two_results_is_not_understood(self):
        one = sas_result(self.VARIABLES, [(2016.0, "Jan", 40.0)])
        report, _ = _open(lambda query, expressions: [one, one])
        with pytest.raises(sasva.NotUnderstood, match="dd11769"):
            sasva._ask(report, "dd11769", ())

    def test_a_job_that_did_not_finish_is_an_error(self):
        report, _ = _open(lambda query, expressions: FakeResponse(status=201, body={"state": "running"}))
        with pytest.raises(RuntimeError, match="running"):
            sasva._ask(report, "dd11769", ())


class TestWhatTheLiveServiceDoes:
    """Seen on the real dashboard on 2026-12-22, not in the page recording."""
    VARIABLES = [("Zone", "bi8413", "text"), ("Deaths", "bi8281", "number")]

    def _answer(self, result):
        report, _ = _open(lambda query, expressions: result)
        return sasva._ask(report, "dd11769", ())

    def test_a_short_answer_holds_the_text_itself_not_positions(self):
        answer = self._answer(sas_result(self.VARIABLES, [("Alberta", 3.0), ("T40.0,T40.1", 2.0), (None, 1.0)], indexed=False))
        assert answer.rows == [("Alberta", 3), ("T40.0,T40.1", 2), (None, 1)]

    def test_a_position_in_an_answer_that_says_it_holds_text_is_refused(self):
        result = sas_result(self.VARIABLES, [("Alberta", 3.0)], indexed=False)
        result["data"]["valueList"][0] = [0]
        with pytest.raises(sasva.NotUnderstood, match="dd11769.*Zone"):
            self._answer(result)

    def test_text_in_an_answer_that_says_it_holds_positions_is_refused(self):
        result = sas_result(self.VARIABLES, [("Alberta", 3.0)])
        result["data"]["valueList"][0] = ["Alberta"]
        with pytest.raises(sasva.NotUnderstood, match="dd11769.*Zone"):
            self._answer(result)

    def test_an_answer_the_service_cut_short_is_a_warning_and_reads_as_truncated(self):
        answer = self._answer(sas_result(self.VARIABLES, [("Alberta", 3.0)], available=3269))
        assert answer.truncated is True and answer.rows == [("Alberta", 3)]

    def test_any_other_warning_is_a_failure(self):
        result = sas_result(self.VARIABLES, [("Alberta", 3.0)], status="warning", messages=[("somethingElse", "Rows were dropped.")])
        with pytest.raises(sasva.QueryFailed, match="dd11769.*Rows were dropped"):
            self._answer(result)

    def test_a_warning_that_does_not_say_why_is_a_failure(self):
        with pytest.raises(sasva.QueryFailed, match="dd11769"):
            self._answer(sas_result(self.VARIABLES, [("Alberta", 3.0)], status="warning"))

    @pytest.mark.parametrize("indexed", [True, False])
    def test_a_dot_in_a_number_column_is_sass_missing_value(self, indexed):
        result = sas_result(self.VARIABLES, [("Alberta", 3.0), ("Calgary", 2.0)], indexed=indexed)
        result["data"]["valueList"][1] = [".", 2.0]
        assert self._answer(result).rows == [("Alberta", None), ("Calgary", 2)]

    def test_position_minus_one_in_a_text_column_is_no_value(self):
        result = sas_result(self.VARIABLES, [("Alberta", 3.0), ("Calgary", 2.0)])
        result["data"]["valueList"][0] = [0, -1]
        assert self._answer(result).rows == [("Alberta", 3), (None, 2)]

    @pytest.mark.parametrize("position", [-2, 2, 1.0, True])
    def test_any_other_position_outside_the_string_table_is_refused(self, position):
        result = sas_result(self.VARIABLES, [("Alberta", 3.0), ("Calgary", 2.0)])
        result["data"]["valueList"][0] = [0, position]
        with pytest.raises(sasva.NotUnderstood, match="dd11769.*Zone"):
            self._answer(result)

    def test_a_computed_figure_is_kept_to_twelve_significant_digits(self):
        # The service works averages out on each request and its last digits differ from one run
        # to the next (418.66666666666674, then 418.6666666666667, on the same data).
        first = self._answer(sas_result(self.VARIABLES, [("a", 418.66666666666674), ("b", 0.22916666666666663), ("c", 14.138)]))
        again = self._answer(sas_result(self.VARIABLES, [("a", 418.6666666666667), ("b", 0.2291666666666666), ("c", 14.138)]))
        assert first.rows == again.rows == [("a", 418.666666667), ("b", 0.229166666667), ("c", 14.138)]

    def test_a_large_whole_number_and_a_tiny_figure_keep_their_value(self):
        answer = self._answer(sas_result(self.VARIABLES, [("a", 4756408.0), ("b", 0.000012345678912345), ("c", -3.5)]))
        assert answer.rows == [("a", 4756408), ("b", 0.0000123456789123), ("c", -3.5)]

    def test_an_answer_whose_rows_are_kept_in_a_separate_file_is_refused_not_read_as_empty(self):
        # What the page itself receives for a longer answer (it asks with embeddedData=limited).
        result = sas_result(self.VARIABLES, [("Alberta", 3.0)])
        del result["data"], result["stringTable"]
        result["dataFile"] = {"@element": "DataFile", "rowCount": 102, "format": "CSV", "file": "/reportData/results/x/files/dd.csv"}
        with pytest.raises(sasva.NotUnderstood, match="dd11769.*without its rows"):
            self._answer(result)

    @pytest.mark.parametrize("said", [0, 2, 102, None])
    def test_an_answer_that_holds_another_number_of_rows_than_it_says_is_refused(self, said):
        result = sas_result(self.VARIABLES, [("Alberta", 3.0)])
        result["data"]["rowCount"] = said
        with pytest.raises(sasva.NotUnderstood, match="dd11769.*rows"):
            self._answer(result)

    def test_columns_of_unequal_length_are_refused(self):
        result = sas_result(self.VARIABLES, [("Alberta", 3.0), ("Calgary", 2.0)])
        result["data"]["valueList"][1] = [3.0]
        with pytest.raises(sasva.NotUnderstood, match="dd11769"):
            self._answer(result)

    def test_a_variable_finds_its_column_by_name_not_by_position(self):
        result = sas_result(self.VARIABLES, [("Alberta", 3.0), ("Calgary", 2.0)])
        result["columns"].reverse()
        result["data"]["valueList"].reverse()
        assert self._answer(result).rows == [("Alberta", 3), ("Calgary", 2)]

    def test_a_variable_whose_column_the_answer_does_not_hold_is_refused(self):
        result = sas_result(self.VARIABLES, [("Alberta", 3.0)])
        result["variables"][1]["column"] = "c9"
        with pytest.raises(sasva.NotUnderstood, match="dd11769.*Deaths"):
            self._answer(result)

    def test_a_dot_in_a_text_column_stays_text(self):
        answer = self._answer(sas_result(self.VARIABLES, [(".", 3.0)], indexed=False))
        assert answer.rows == [(".", 3)]

    def test_a_number_column_that_holds_text_is_refused(self):
        result = sas_result(self.VARIABLES, [("Alberta", 3.0)])
        result["data"]["valueList"][1] = ["3"]
        with pytest.raises(sasva.NotUnderstood, match="dd11769.*Deaths"):
            self._answer(result)


class TestBeingSignedOutPartWay:
    def test_it_signs_in_again_once_and_asks_again(self):
        bounced = []

        def answer(query, expressions):
            if not bounced:
                bounced.append(True)
                return FakeResponse(status=200, history=[FakeResponse(status=302)])     # followed to the sign-in page
            return sas_result([("N", "bi1", "number")], [(7.0,)])
        report, site = _open(answer)
        assert sasva._ask(report, "dd11769", ()).rows == [(7,)]
        assert site.sign_ins == 2
        assert site.jobs[-1]["headers"]["X-CSRF-TOKEN"] == "token-2" and site.jobs[-1]["params"]["executorId"] == "executor-2"

    def test_a_second_bounce_is_an_error(self):
        report, site = _open(lambda query, expressions: FakeResponse(status=403))
        with pytest.raises(RuntimeError, match="403"):
            sasva._ask(report, "dd11769", ())
        assert len(site.jobs) == 2


class TestAConnectionThatDropsPartWay:
    """A full pull is thousands of requests over a quarter of an hour: one dropped connection must
    not throw the rest away. The queries only read, so asking again is safe."""

    def _dropping(self, times):
        dropped = []

        def answer(query, expressions):
            if len(dropped) < times:
                dropped.append(True)
                raise ConnectionResetError("connection reset by peer")
            return sas_result([("N", "bi1", "number")], [(7.0,)])
        return answer

    def test_it_waits_and_asks_once_more(self, no_waiting):
        report, site = _open(self._dropping(1))
        assert sasva._ask(report, "dd11769", ()).rows == [(7,)]
        assert len(site.jobs) == 2 and site.sign_ins == 1
        assert no_waiting == [sasva.PAUSE_SECONDS, sasva.RETRY_SECONDS, sasva.PAUSE_SECONDS]
        assert site.jobs[0]["params"]["jobId"] != site.jobs[1]["params"]["jobId"]

    def test_a_second_drop_is_an_error(self):
        report, site = _open(self._dropping(2))
        with pytest.raises(ConnectionResetError):
            sasva._ask(report, "dd11769", ())
        assert len(site.jobs) == 2

    def test_every_try_counts_toward_the_ceiling(self):
        report, _ = _open(self._dropping(1))
        sasva._ask(report, "dd11769", ())
        assert report.requests == 6


# ---- walking a chart's dropdowns ---------------------------------------------------------------------

PROMPTS = _prompts(sasva.Definition(CONTENT))
BY_QUERY = {p.query: p for p in PROMPTS.values()}
TIME, GEO, DRUG, ZONE = (PROMPTS[e] for e in ("ve27860", "ve48596", "ve8417", "ve8408"))
DEATH_ROWS = [("Year", ref("dd11769", "bi9784"), "number"), ("Time Period", ref("dd11769", "bi25423"), "text"),
              ("Deaths (counts)", ref("dd11769", "bi8281"), "number")]


def deaths_page(query, expressions):
    """Two times, two geographies, one drug group; the zones on offer depend on the geography."""
    if query == TIME.query:
        return offers(TIME, ["Month", "Year"])
    if query == GEO.query:
        return offers(GEO, ["Alberta", "Zone"])
    if query == DRUG.query:
        return offers(DRUG, ["Any opioid"])
    if query == ZONE.query:
        return offers(ZONE, ["Alberta"] if f"eq(${{{GEO.item}}},'Alberta')" in expressions else ["Calgary Zone", "North Zone"])
    return sas_result(DEATH_ROWS, [(2016.0, "Jan", float(len(expressions)))])


class TestWalkingTheDropdowns:
    def test_one_chart_query_per_combination_the_dropdowns_offer(self):
        report, site = _open(deaths_page)
        table = sasva.chart_rows(report, _chart(report.definition, DEATHS_COUNTS))
        assert table.columns == ("Time", "Geo", "Drug group", "Zone", "Year", "Time Period", "Deaths (counts)")
        assert table.dropdowns == ("Time", "Geo", "Drug group", "Zone")
        assert table.rows == [
            ("Month", "Alberta", "Any opioid", "Alberta", 2016, "Jan", 4),
            ("Month", "Zone", "Any opioid", "Calgary Zone", 2016, "Jan", 4),
            ("Month", "Zone", "Any opioid", "North Zone", 2016, "Jan", 4),
            ("Year", "Alberta", "Any opioid", "Alberta", 2016, "Jan", 4),
            ("Year", "Zone", "Any opioid", "Calgary Zone", 2016, "Jan", 4),
            ("Year", "Zone", "Any opioid", "North Zone", 2016, "Jan", 4)]
        assert [j["query"] for j in site.jobs].count("dd11769") == 6

    def test_a_dropdown_is_asked_with_the_choices_made_before_it(self):
        report, site = _open(deaths_page)
        sasva.chart_rows(report, _chart(report.definition, DEATHS_COUNTS))
        zone_questions = [j["expressions"] for j in site.jobs if j["query"] == ZONE.query]
        assert [f"eq(${{{TIME.item}}},'Month')", f"eq(${{{GEO.item}}},'Zone')", f"eq(${{{DRUG.item}}},'Any opioid')"] in zone_questions
        assert all(len(e) == 3 for e in zone_questions)
        assert [j["expressions"] for j in site.jobs if j["query"] == TIME.query] == [[]]

    def test_a_second_chart_on_the_page_does_not_ask_the_dropdowns_again(self):
        report, site = _open(deaths_page)
        sasva.chart_rows(report, _chart(report.definition, DEATHS_COUNTS))
        asked = len(site.jobs)
        sasva.chart_rows(report, _chart(report.definition, "ve8448"))      # the rates chart, same dropdowns
        assert [j["query"] for j in site.jobs[asked:]] == ["dd11757"] * 6

    def test_a_dropdown_that_is_also_a_column_is_written_once(self):
        chart_ = _chart(sasva.Definition(CONTENT), "ve8562")      # deaths by age and sex: a Year dropdown and a Year column
        year, drug = chart_.prompts
        columns = [("Age group", "x1", "text"), ("Year", ref(chart_.query, year.item), "number"), ("Deaths", "x2", "number")]

        def answer(query, expressions):
            if query == year.query:
                return offers(year, [2025.0, 2026.0])
            if query == drug.query:
                return offers(drug, ["Any opioid"])
            return sas_result(columns, [("20-24", 2026.0 if ",2026)" in expressions[0] else 2025.0, 3.0)])
        report, _ = _open(answer)
        table = sasva.chart_rows(report, _chart(report.definition, "ve8562"))
        assert table.columns == ("Drug group", "Age group", "Year", "Deaths")
        assert table.dropdowns == ("Year", "Drug group")      # every column a dropdown decides, as the sheet names it
        assert table.rows == [("Any opioid", "20-24", 2025, 3), ("Any opioid", "20-24", 2026, 3)]

    def test_a_combination_with_nothing_to_show_adds_no_rows(self):
        def answer(query, expressions):
            if query == "dd11769" and f"eq(${{{TIME.item}}},'Year')" in expressions:
                return sas_result(DEATH_ROWS, [])
            return deaths_page(query, expressions)
        report, _ = _open(answer)
        table = sasva.chart_rows(report, _chart(report.definition, DEATHS_COUNTS))
        assert len(table.rows) == 3 and {row[0] for row in table.rows} == {"Month"}

    def test_rows_come_back_in_one_fixed_order_with_blanks_first(self):
        def answer(query, expressions):
            if query == "dd11769":
                return sas_result(DEATH_ROWS, [(2017.0, "Jan", 1.0), (2016.0, "Feb", None), (2016.0, None, 2.0), (2016.0, "Feb", 5.0)])
            return deaths_page(query, expressions)
        report, _ = _open(answer)
        rows = [row[4:] for row in sasva.chart_rows(report, _chart(report.definition, DEATHS_COUNTS)).rows[:4]]
        assert rows == [(2016, None, 2), (2016, "Feb", None), (2016, "Feb", 5), (2017, "Jan", 1)]

    def test_a_row_with_nothing_in_it_is_not_a_row(self):
        def answer(query, expressions):
            if query == "dd11769":
                return sas_result(DEATH_ROWS, [(2016.0, "Jan", 4.0), (None, None, None)])
            return deaths_page(query, expressions)
        report, _ = _open(answer)
        table = sasva.chart_rows(report, _chart(report.definition, DEATHS_COUNTS))
        assert len(table.rows) == 6 and all(row[4:] == (2016, "Jan", 4) for row in table.rows)

    def test_a_chart_with_no_dropdowns_is_one_query(self):
        report, site = _open(lambda query, expressions: sas_result([("Site", "x", "text"), ("Visits", "y", "number")], [("A", 3.0)]))
        table = sasva.chart_rows(report, _chart(report.definition, "ve1297"))
        assert (table.columns, table.rows, len(site.jobs)) == (("Site", "Visits"), [("A", 3)], 1)


EMS_WEEKLY = "ve12515"      # Level is required; Location and Year open unset


def _ems(truncated_until=None, shows_location=True):
    chart_ = _chart(sasva.Definition(CONTENT), EMS_WEEKLY)
    level, location, year = (next(p for p in chart_.prompts if p.column == name) for name in ("Level", "Location", "Year"))

    def answer(query, expressions):
        for prompt, values in ((level, ["Provincial", "Zone"]), (location, ["Calgary"]), (year, [2025.0, 2026.0])):
            if query == prompt.query:
                return offers(prompt, values)
        rows = [(2025.0 if any(e.endswith(",2025)") for e in expressions) else 2026.0, 1.0, "Calgary", float(len(expressions)))]
        columns = [("Year", ref("dd12756", year.item), "number"), ("Week", "x2", "number"),
                   ("Location", ref("dd12756", location.item), "text"), ("EMS responses", "x3", "number")]
        if not shows_location:
            columns, rows = columns[:2] + columns[3:], [row[:2] + row[3:] for row in rows]
        cut = truncated_until is not None and len(expressions) < truncated_until
        return sas_result(columns, rows, available=9 if cut else None)
    return answer, (level, location, year)


class TestOnlyTheReportsOwnCharts:
    """A chart handed to the reader must be one the report itself describes: a hand-made one could
    drop a required dropdown or name another stored query, which the page never sends."""

    def test_a_chart_with_its_dropdowns_taken_off_is_refused_and_nothing_is_sent(self):
        report, site = _open(deaths_page)
        chart_ = _chart(report.definition, DEATHS_COUNTS)
        with pytest.raises(ValueError, match="ve11772.*not one of this report's charts"):
            sasva.chart_rows(report, dataclasses.replace(chart_, prompts=()))
        assert site.jobs == []

    def test_a_chart_pointed_at_another_stored_query_is_refused(self):
        report, site = _open(deaths_page)
        chart_ = _chart(report.definition, "ve1297")
        with pytest.raises(ValueError, match="not one of this report's charts"):
            sasva.chart_rows(report, dataclasses.replace(chart_, query="dd2142"))
        assert site.jobs == []


class TestOptionalDropdowns:
    def test_one_that_opens_unset_is_left_unset(self):
        answer, (level, location, year) = _ems()
        report, site = _open(answer)
        table = sasva.chart_rows(report, _chart(report.definition, EMS_WEEKLY))
        assert table.columns == ("Level", "Year", "Week", "Location", "EMS responses")
        assert table.dropdowns == ("Level",)
        assert [row[0] for row in table.rows] == ["Provincial", "Zone"]
        assert {j["query"] for j in site.jobs} == {level.query, "dd12756"}

    def test_it_is_walked_when_the_unfiltered_answer_is_cut_off(self):
        answer, (level, location, year) = _ems(truncated_until=3)
        report, site = _open(answer)
        table = sasva.chart_rows(report, _chart(report.definition, EMS_WEEKLY))
        assert table.columns == ("Level", "Year", "Week", "Location", "EMS responses")
        assert table.dropdowns == ("Level", "Location", "Year")
        assert table.rows == [("Provincial", 2025, 1, "Calgary", 3), ("Provincial", 2026, 1, "Calgary", 3),
                              ("Zone", 2025, 1, "Calgary", 3), ("Zone", 2026, 1, "Calgary", 3)]
        assert {location.query, year.query} <= {j["query"] for j in site.jobs}

    def test_one_left_unset_whose_field_the_chart_does_not_show_is_refused(self):
        # Unset, the chart would then show one figure for every location together, and the file
        # would be thinner than the dashboard with nothing to say so.
        answer, (level, location, year) = _ems(shows_location=False)
        report, _ = _open(answer)
        with pytest.raises(sasva.NotUnderstood, match="ve12515.*Location"):
            sasva.chart_rows(report, _chart(report.definition, EMS_WEEKLY))

    def test_an_answer_cut_off_with_every_dropdown_chosen_is_an_error(self):
        answer, _ = _ems(truncated_until=99)
        report, _ = _open(answer)
        with pytest.raises(RuntimeError, match="ve12515.*cut off"):
            sasva.chart_rows(report, _chart(report.definition, EMS_WEEKLY))


class TestDropdownsTheReaderCannotWalk:
    def _refused(self, drug_answer, match):
        def answer(query, expressions):
            return drug_answer if query == DRUG.query else deaths_page(query, expressions)
        report, _ = _open(answer)
        with pytest.raises(sasva.NotUnderstood, match=match):
            sasva.chart_rows(report, _chart(report.definition, DEATHS_COUNTS))

    def test_one_that_offers_nothing(self):
        self._refused(offers(DRUG, []), "ve8417.*no values")

    def test_one_that_offers_a_blank(self):
        self._refused(offers(DRUG, ["Any opioid", None]), "ve8417.*blank")

    @pytest.mark.parametrize("blank", ["", "  "])
    def test_one_that_offers_empty_text(self, blank):
        # A dropdown's list is a short answer, which holds the text itself: a blank arrives as "".
        self._refused(offers(DRUG, ["Any opioid", blank], indexed=False), "ve8417.*blank")

    def test_one_whose_own_list_is_cut_off(self):
        self._refused(offers(DRUG, ["Any opioid"], available=40), "ve8417.*cut off")

    def test_one_whose_answer_does_not_hold_its_own_field(self):
        self._refused(sas_result([("Something", "x9", "text")], [("a",)]), "ve8417")

    def test_two_columns_with_one_name(self):
        def answer(query, expressions):
            if query == "dd11769":
                return sas_result([("Zone", "x1", "text"), ("Deaths", "x2", "number")], [("a", 1.0)])
            return deaths_page(query, expressions)
        report, _ = _open(answer)
        with pytest.raises(sasva.NotUnderstood, match="ve11772.*Zone"):
            sasva.chart_rows(report, _chart(report.definition, DEATHS_COUNTS))

    def test_a_chart_whose_columns_change_between_combinations(self):
        def answer(query, expressions):
            if query == "dd11769" and f"eq(${{{TIME.item}}},'Year')" in expressions:
                return sas_result(DEATH_ROWS[:2], [(2016.0, "Jan")])
            return deaths_page(query, expressions)
        report, _ = _open(answer)
        with pytest.raises(sasva.NotUnderstood, match="ve11772.*columns"):
            sasva.chart_rows(report, _chart(report.definition, DEATHS_COUNTS))


def _any_page(modified="2026-11-29T14:35:51.099Z"):
    def answer(query, expressions):
        prompt = BY_QUERY.get(query)
        if prompt:
            return offers(prompt, ["A"])
        return sas_result([("N", "x", "number")], [(1.0,)], modified=modified)
    return answer


class TestTableDates:
    def test_one_date_per_source_table_from_one_chart_each(self):
        report, site = _open(_any_page())
        dates = sasva.table_dates(report)
        assert len(dates) == 17 and set(dates.values()) == {LOADED}
        assert dates["1.DEATHS OVERVIEW"] == LOADED
        chart_queries = {c.query for c in report.charts}
        assert sum(1 for j in site.jobs if j["query"] in chart_queries) == 17

    def test_an_answer_without_a_date_is_an_error(self):
        report, _ = _open(_any_page(modified=None))
        with pytest.raises(RuntimeError, match="no load date"):
            sasva.table_dates(report)


class TestNoQueryOfOurOwn:
    def test_nothing_public_takes_a_query_or_a_filter(self):
        import inspect
        allowed = {"self", "url", "session", "report", "chart", "content"}
        seen = []
        for name, thing in vars(sasva).items():
            if name.startswith("_") or getattr(thing, "__module__", None) != sasva.__name__:
                continue
            callables = [thing] if inspect.isfunction(thing) else [
                member for member_name, member in vars(thing).items()
                if inspect.isfunction(member) and (not member_name.startswith("_") or member_name == "__init__")]
            for function in callables:
                if dataclasses_generated(function):
                    continue
                seen.append(function.__qualname__)
                assert set(inspect.signature(function).parameters) <= allowed, function.__qualname__
        assert {"open_report", "chart_rows", "table_dates"} <= set(seen)


def dataclasses_generated(function):
    return function.__qualname__.endswith(".__init__") and function.__qualname__.split(".")[0] in (
        "Prompt", "Chart", "Answer", "Table")


class TestRealAnswers:
    """Four answers the real page received on 2026-12-22, as the service sent them."""
    ANSWERS = load("sasva_alberta_answers.json")

    def _read(self, query):
        return sasva._read(sasva.Definition(CONTENT), query, self.ANSWERS[query])

    def test_a_crosstab_with_missing_numbers_and_a_row_with_no_label(self):
        answer = self._read("dd2142")
        assert answer.columns == ("Site", "Calgary", "Central", "Edmonton", "North", "South", "Total")
        assert answer.rows[0] == ("Community Pharmacy", 633, 226, 669, 171, 126, 1825)
        assert ("Corrections", 2, 1, 4, None, 2, 9) in answer.rows
        assert answer.rows[-1] == (None,) * 7 and len(answer.rows) == 20
        assert answer.formats[1] == "COMMA15." and answer.table_modified == dt.datetime(2026, 11, 29, 14, 35, 47, 815000, tzinfo=UTC)

    def test_a_short_list_of_years(self):
        assert self._read("dd12775").rows == [(year,) for year in range(2018, 2027)]

    def test_text_with_commas_in_it(self):
        assert self._read("dd1970").rows == [("T40.0,T40.1,T40.2,T40.3,T40.4,T40.6,F11",)]

    def test_a_percentage_is_a_fraction_with_a_percent_format(self):
        answer = self._read("dd6791")
        assert answer.rows == [(2018, 0.852)] and answer.formats == ("BEST12.", "PERCENT12.1")


def test_the_reader_and_the_alberta_source_import_nothing_heavy():
    """The registry imports the Alberta source to build its contract, and the web image imports the
    registry: neither module may pull in a browser driver, a workbook library or an HTTP client."""
    code = ("import sys; import data_scraping.sources.abSubstanceSurveillance; "
            "print(sorted({'selenium', 'openpyxl', 'requests', 'pandas'} & set(sys.modules)))")
    done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True)
    assert done.stdout.strip() == "[]"
