import datetime as dt

import pytest

from data_scraping.scraping_utilities import arcgis

LAYER = "https://example.org/arcgis/rest/services/Things/FeatureServer/0"


def _server(monkeypatch, rows, page_size, count=None):
    """A fake layer: answers the count query and pages `rows` at `page_size`, like ArcGIS does."""
    calls = []

    def get_json(url, params):
        calls.append((url, dict(params)))
        if params.get("returnCountOnly"):
            return {"count": len(rows) if count is None else count}
        offset = params["resultOffset"]
        page = rows[offset:offset + page_size]
        body = {"features": [{"attributes": row} for row in page]}
        if offset + page_size < len(rows):
            body["exceededTransferLimit"] = True
        return body
    monkeypatch.setattr(arcgis, "_get_json", get_json)
    return calls


def test_query_all_stitches_pages_in_order(monkeypatch):
    rows = [{"id": n} for n in range(5)]
    calls = _server(monkeypatch, rows, page_size=2)
    assert arcgis.query_all(LAYER + "/", "id") == rows
    queries = [params for url, params in calls if not params.get("returnCountOnly")]
    assert [q["resultOffset"] for q in queries] == [0, 2, 4]
    assert all(url == LAYER + "/query" for url, _ in calls)
    assert all(q["orderByFields"] == "id" and q["returnGeometry"] == "false" for q in queries)


def test_query_all_single_page_makes_one_data_request(monkeypatch):
    calls = _server(monkeypatch, [{"id": 1}, {"id": 2}], page_size=1000)
    assert len(arcgis.query_all(LAYER, "id")) == 2
    assert len(calls) == 2   # the count + one page


def test_query_all_raises_when_rows_do_not_match_the_layer_count(monkeypatch):
    _server(monkeypatch, [{"id": 1}, {"id": 2}], page_size=1000, count=3)
    with pytest.raises(RuntimeError, match="returned 2 rows, the layer reports 3"):
        arcgis.query_all(LAYER, "id")


def test_query_all_raises_instead_of_looping_on_an_empty_page(monkeypatch):
    def get_json(url, params):
        if params.get("returnCountOnly"):
            return {"count": 10}
        return {"features": [], "exceededTransferLimit": True}
    monkeypatch.setattr(arcgis, "_get_json", get_json)
    with pytest.raises(RuntimeError, match="reports more rows but returned none"):
        arcgis.query_all(LAYER, "id")


def test_query_all_raises_without_features(monkeypatch):
    monkeypatch.setattr(arcgis, "_get_json", lambda url, params: {"count": 1})
    with pytest.raises(RuntimeError, match="no 'features'"):
        arcgis.query_all(LAYER, "id")


class _Response:
    def __init__(self, status, data):
        self.status, self.data = status, data


def _http(monkeypatch, response):
    class Pool:
        def __init__(self, **kwargs): pass
        def request(self, method, url, **kwargs): return response
    monkeypatch.setattr(arcgis.urllib3, "PoolManager", Pool)


def test_error_body_with_http_200_raises(monkeypatch):
    # ArcGIS reports a retired layer or a bad query as HTTP 200 + {"error": ...}
    _http(monkeypatch, _Response(200, b'{"error": {"code": 400, "message": "Invalid URL"}}'))
    with pytest.raises(RuntimeError, match="Invalid URL"):
        arcgis.layer_info(LAYER)


def test_http_failure_raises(monkeypatch):
    _http(monkeypatch, _Response(503, b""))
    with pytest.raises(RuntimeError, match="HTTP 503"):
        arcgis.layer_info(LAYER)


def test_layer_info_returns_the_metadata(monkeypatch):
    _http(monkeypatch, _Response(200, b'{"name": "Things", "editingInfo": {"dataLastEditDate": 1795453299697}}'))
    info = arcgis.layer_info(LAYER)
    assert info["name"] == "Things"
    assert arcgis.last_edit_date(info) == dt.date(2026, 11, 23)


@pytest.mark.parametrize("info", [{}, {"editingInfo": None}, {"editingInfo": {}},
                                  {"editingInfo": {"dataLastEditDate": None}},
                                  {"editingInfo": {"dataLastEditDate": "2026-11-23"}}])
def test_last_edit_date_raises_when_the_layer_reports_none(info):
    # "unchanged" must never be the answer to "I could not tell"
    with pytest.raises(RuntimeError, match="dataLastEditDate"):
        arcgis.last_edit_date(info)


def test_epoch_ms_date_is_utc():
    assert arcgis.epoch_ms_date(1730178000000) == dt.date(2024, 10, 29)   # 2024-10-29T05:00Z
