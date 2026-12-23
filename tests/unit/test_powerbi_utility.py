import base64
import datetime as dt
import json

import pytest

from data_scraping.scraping_utilities import powerbi

TOKEN = base64.b64encode(json.dumps({"k": "key-123", "t": "tenant"}).encode()).decode().rstrip("=")
EMBED = f"https://app.powerbi.com/view?r={TOKEN}&pageName=p1"
EMBED_PAGE = b"<script>var resolvedClusterUri = 'https://wabi-x-redirect.analysis.windows.net/';</script>"


def _visual(name, projections, query=None, title=None):
    single = {"visualType": "columnChart",
              "projections": {role: [{"queryRef": ref} for ref in refs] for role, refs in projections.items()}}
    if title:
        single["vcObjects"] = {"title": [{"properties": {"text": {"expr": {"Literal": {"Value": title}}}}}]}
    container = {"config": json.dumps({"name": name, "singleVisual": single})}
    if query is not None:
        container["query"] = json.dumps(query)
    return container


def _definition(visuals, refreshed="2026-11-23T14:42:00.087", edited="2026-11-20T10:00:00"):
    return {"models": [{"id": 77, "dbName": "db-guid", "LastRefreshTime": refreshed}],
            "exploration": {"report": {"objectId": "report-guid", "lastUpdatedTime": edited},
                            "sections": [{"name": "p1", "displayName": "Page one", "visualContainers": visuals},
                                         {"name": "p2", "displayName": "Page two", "visualContainers": []}]}}


def _report(visuals, **kw):
    return powerbi.Report("https://api.example.org", "key-123", _definition(visuals, **kw))


def _data(schema, rows, dicts=None, complete=True, names=None):
    first = dict(rows[0], S=schema)
    shape = {"PH": [{"DM0": [first] + rows[1:]}], "IC": complete}
    if dicts:
        shape["ValueDicts"] = dicts
    select = [{"Value": column["N"], "Name": (names or {}).get(column["N"], column["N"])} for column in schema]
    return {"descriptor": {"Select": select}, "dsr": {"DS": [shape]}}


# --- opening a report ----------------------------------------------------------------------------

def test_resource_key_comes_from_the_embed_link():
    assert powerbi.resource_key(EMBED) == "key-123"


@pytest.mark.parametrize("url", ["https://app.powerbi.com/view", "https://app.powerbi.com/view?r=not-base64!",
                                 "https://app.powerbi.com/view?r=" + base64.b64encode(b'{"t": 1}').decode()])
def test_a_link_that_is_not_publish_to_web_is_refused(url):
    with pytest.raises(RuntimeError, match="not a Power BI publish-to-web link"):
        powerbi.resource_key(url)


def test_open_report_resolves_the_cluster_and_fetches_the_definition(monkeypatch):
    calls = []

    def request(method, url, headers=None, body=None):
        calls.append((method, url, headers))
        return EMBED_PAGE if url == EMBED else json.dumps(_definition([])).encode()
    monkeypatch.setattr(powerbi, "_request", request)
    report = powerbi.open_report(EMBED)
    assert report.api == "https://wabi-x-api.analysis.windows.net" and report.key == "key-123"
    assert calls[1][1] == "https://wabi-x-api.analysis.windows.net/public/reports/key-123/modelsAndExploration?preferReadOnlySession=true"
    assert calls[1][2]["X-PowerBI-ResourceKey"] == "key-123" and len(calls) == 2


def test_open_report_raises_when_the_cluster_is_not_named(monkeypatch):
    monkeypatch.setattr(powerbi, "_request", lambda *a, **k: b"<html></html>")
    with pytest.raises(RuntimeError, match="resolvedClusterUri"):
        powerbi.open_report(EMBED)


def test_http_failure_raises(monkeypatch):
    class Response:
        status, data = 403, b""

    class Pool:
        def __init__(self, **kwargs): pass
        def request(self, method, url, **kwargs): return Response()
    monkeypatch.setattr(powerbi.urllib3, "PoolManager", Pool)
    with pytest.raises(RuntimeError, match="HTTP 403"):
        powerbi._request("GET", "https://example.org")


def test_last_refresh_date_is_the_later_of_refresh_and_report_edit():
    assert powerbi.last_refresh_date(_report([])) == dt.date(2026, 11, 23)
    assert powerbi.last_refresh_date(_report([], edited="2026-11-30T09:00:00.5")) == dt.date(2026, 11, 30)
    assert powerbi.last_refresh_date(_report([], refreshed=None)) == dt.date(2026, 11, 20)


def test_last_refresh_date_raises_when_nothing_is_reported():
    # "unchanged" must never be the answer to "I could not tell"
    with pytest.raises(RuntimeError, match="LastRefreshTime"):
        powerbi.last_refresh_date(_report([], refreshed="", edited=None))


# --- finding a chart -----------------------------------------------------------------------------

def test_find_visual_matches_by_the_fields_shown_not_by_id():
    weekly = _visual("abc", {"Category": ["Cal.Week"], "Y": ["Calls"]})
    monthly = _visual("def", {"Category": ["Cal.Year", "Cal.Month"], "Y": ["Calls"]})
    report = _report([weekly, monthly, {"config": "not json"}])
    assert powerbi.find_visual(report, "p1", {"Category": ["Cal.Week"], "Y": ["Calls"]}) is weekly
    assert powerbi.find_visual(report, "p1", {"Category": ["Cal.Year", "Cal.Month"]}) is monthly


def test_find_visual_ignores_roles_it_was_not_asked_about():
    chart = _visual("abc", {"Category": ["Id"], "Value": ["Rate"], "Tooltips": ["Name", "Calls"]})
    assert powerbi.find_visual(_report([chart]), "p1", {"Category": ["Id"], "Value": ["Rate"]}) is chart


def test_find_visual_raises_on_none_or_several():
    twins = [_visual("a", {"Y": ["Calls"]}), _visual("b", {"Y": ["Calls"]})]
    with pytest.raises(RuntimeError, match="found 2"):
        powerbi.find_visual(_report(twins), "p1", {"Y": ["Calls"]})
    with pytest.raises(RuntimeError, match="found 0"):
        powerbi.find_visual(_report(twins), "p1", {"Y": ["Deaths"]})


def test_find_visual_names_the_pages_when_the_page_is_gone():
    with pytest.raises(RuntimeError, match=r"p9 not found.*p1 \(Page one\), p2 \(Page two\)"):
        powerbi.find_visual(_report([]), "p9", {"Y": ["Calls"]})


def test_visual_title_reads_a_fixed_title_only():
    assert powerbi.visual_title(_visual("a", {}, title="'Calls by week, 2025 to 2026'")) == "Calls by week, 2025 to 2026"
    assert powerbi.visual_title(_visual("a", {})) is None


# --- decoding ------------------------------------------------------------------------------------

@pytest.mark.parametrize("raw, value", [("9L", 9), ("-3L", -3), ("114.94252873563218D", 114.94252873563218),
                                        ("12D", 12.0), ("''", None), ("null", None), ("'Alta Vista'", "Alta Vista"),
                                        ("'O''Brien'", "O'Brien"), (7, 7), (None, None), ("plain", "plain")])
def test_literal(raw, value):
    assert powerbi.literal(raw) == value


def test_decode_plain_rows_uses_the_descriptor_names():
    data = _data([{"N": "G0", "T": 7}, {"N": "M0", "T": 4}], [{"C": [1764547200000, 83]}, {"C": [1765152000000, 66]}],
                 names={"G0": "Calendar.Start of Week", "M0": "Calls"})
    assert powerbi.decode_rows(data) == [{"Calendar.Start of Week": 1764547200000, "Calls": 83},
                                         {"Calendar.Start of Week": 1765152000000, "Calls": 66}]


def test_decode_repeat_and_null_masks():
    schema = [{"N": "G0"}, {"N": "M0"}, {"N": "M1"}]
    rows = [{"C": [3001, "''", "9L"]},
            {"C": [3002], "R": 0b110},             # M0 and M1 repeat the row above
            {"C": [3003, "5L"], "Ø": 0b010},       # M0 is null
            {"C": ["7L"], "R": 0b100, "Ø": 0b001}]  # G0 null, M1 repeats
    assert powerbi.decode_rows(_data(schema, rows)) == [
        {"G0": 3001, "M0": "''", "M1": "9L"}, {"G0": 3002, "M0": "''", "M1": "9L"},
        {"G0": 3003, "M0": None, "M1": "5L"}, {"G0": None, "M0": "7L", "M1": "5L"}]


def test_decode_looks_values_up_in_the_dictionary():
    schema = [{"N": "G0", "DN": "D0"}, {"N": "M0"}]
    data = _data(schema, [{"C": [1, 535]}, {"C": [0, 472]}], dicts={"D0": ["May", "June"]})
    assert powerbi.decode_rows(data) == [{"G0": "June", "M0": 535}, {"G0": "May", "M0": 472}]


def test_decode_refuses_an_incomplete_result():
    data = _data([{"N": "G0"}], [{"C": [1]}], complete=False)
    with pytest.raises(RuntimeError, match="incomplete"):
        powerbi.decode_rows(data)
    paged = _data([{"N": "G0"}], [{"C": [1]}])
    paged["dsr"]["DS"][0]["RT"] = [["x"]]
    with pytest.raises(RuntimeError, match="incomplete"):
        powerbi.decode_rows(paged)


@pytest.mark.parametrize("rows, message", [
    ([{"C": [1, 2, 3]}], "more values than columns"),
    ([{"C": [1]}], "fewer values than columns"),
    ([{"C": [1], "R": 0b10}], "no row above"),
    ([{"C": [1, 2], "M": [{}]}], "does not handle"),
])
def test_decode_refuses_a_shape_it_does_not_know(rows, message):
    with pytest.raises(RuntimeError, match=message):
        powerbi.decode_rows(_data([{"N": "G0"}, {"N": "M0"}], rows))


def test_decode_refuses_an_error_answer():
    with pytest.raises(RuntimeError, match="no data shape"):
        powerbi.decode_rows({"descriptor": {"Select": []}, "dsr": {"DataShapes": [{"odata.error": {"code": "x"}}]}})


@pytest.mark.parametrize("shape", [{"IC": True}, {"IC": True, "PH": []}, {"IC": True, "PH": [{"DM1": []}]}])
def test_decode_refuses_an_answer_without_its_row_list(shape):
    # Without PH[0].DM0 there is nowhere the rows could be: that is an unknown shape, not "no rows".
    data = {"descriptor": {"Select": [{"Value": "G0", "Name": "Month"}]}, "dsr": {"DS": [shape]}}
    with pytest.raises(RuntimeError, match="no row list"):
        powerbi.decode_rows(data)


def test_decode_reads_an_empty_row_list_as_no_rows():
    data = {"descriptor": {"Select": [{"Value": "G0", "Name": "Month"}]},
            "dsr": {"DS": [{"IC": True, "PH": [{"DM0": []}]}]}}
    assert powerbi.decode_rows(data) == []


# --- replaying a chart's query -------------------------------------------------------------------

def test_query_visual_replays_the_stored_query_unchanged(monkeypatch):
    stored = {"Commands": [{"SemanticQueryDataShapeCommand": {"Query": {"Where": ["the chart's own filter"]}}}]}
    chart = _visual("chart-1", {"Y": ["Calls"]}, query=stored)
    sent = {}

    def request(method, url, headers=None, body=None):
        sent.update(method=method, url=url, headers=headers, body=json.loads(body))
        return json.dumps({"results": [{"result": {"data": _data([{"N": "M0"}], [{"C": [5]}])}}]}).encode()
    monkeypatch.setattr(powerbi, "_request", request)
    assert powerbi.query_visual(_report([chart]), chart) == [{"M0": 5}]
    assert sent["method"] == "POST" and sent["url"] == "https://api.example.org/public/reports/querydata?synchronous=true"
    assert sent["headers"]["X-PowerBI-ResourceKey"] == "key-123"
    query = sent["body"]["queries"][0]
    assert query["Query"] == stored                       # nothing added, nothing removed
    assert query["ApplicationContext"] == {"DatasetId": "db-guid", "Sources": [{"ReportId": "report-guid", "VisualId": "chart-1"}]}
    assert sent["body"]["modelId"] == 77


def test_query_visual_needs_a_stored_query(monkeypatch):
    monkeypatch.setattr(powerbi, "_request", lambda *a, **k: pytest.fail("no request should be made"))
    with pytest.raises(RuntimeError, match="no stored query"):
        powerbi.query_visual(_report([]), _visual("chart-1", {"Y": ["Calls"]}))


def test_query_visual_raises_on_an_answer_without_a_result(monkeypatch):
    chart = _visual("chart-1", {}, query={"Commands": []})
    monkeypatch.setattr(powerbi, "_request", lambda *a, **k: b'{"results": []}')
    with pytest.raises(RuntimeError, match="returned no result"):
        powerbi.query_visual(_report([chart]), chart)


def test_the_module_offers_no_way_to_send_a_query_of_our_own():
    # Deliberate: a public report's endpoint answers questions its page never asks (row-level tables
    # behind aggregated charts). Only a chart's own stored query may be replayed.
    import inspect
    assert list(inspect.signature(powerbi.query_visual).parameters) == ["report", "container"]
