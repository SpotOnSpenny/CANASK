# Read-only helpers for ArcGIS hosted tables (FeatureServer layers), which is how Open Ottawa and
# Ottawa Police publish their open data. Plain JSON over HTTP: no Selenium, no pandas, so this module
# imports anywhere (web image included).
#
# A scraper asks layer_info() first -- one small metadata request -- and only calls query_all() when
# last_edit_date() says the table changed since the version we already hold.

import datetime
import json

import urllib3

_TIMEOUT = urllib3.Timeout(connect=30, read=120)


def _get_json(url, params):
    http = urllib3.PoolManager(retries=urllib3.Retry(total=1, backoff_factor=5))
    response = http.request("GET", url, fields=params, timeout=_TIMEOUT)
    if response.status != 200:
        raise RuntimeError(f"ArcGIS request failed: HTTP {response.status} for {url}")
    body = json.loads(response.data)
    # ArcGIS answers 200 with an error body for a bad query or a renamed/retired layer.
    if not isinstance(body, dict) or "error" in body:
        raise RuntimeError(f"ArcGIS error for {url}: {body.get('error') if isinstance(body, dict) else body!r}")
    return body


def epoch_ms_date(stamp):
    """An ArcGIS epoch-milliseconds timestamp as a UTC date."""
    return datetime.datetime.fromtimestamp(stamp / 1000, datetime.timezone.utc).date()


def layer_info(layer_url):
    """The layer's metadata (fields, editingInfo, maxRecordCount...). One small request."""
    return _get_json(layer_url.rstrip("/"), {"f": "json"})


def last_edit_date(info):
    """The UTC date the layer's DATA last changed. Raises when the layer does not report one: a
    change check that silently read "unchanged" would skip the source forever."""
    stamp = (info.get("editingInfo") or {}).get("dataLastEditDate")
    if isinstance(stamp, bool) or not isinstance(stamp, (int, float)):
        raise RuntimeError(f"layer '{info.get('name')}' reports no editingInfo.dataLastEditDate")
    return epoch_ms_date(stamp)


def query_all(layer_url, order_by, out_fields="*"):
    """Every row's attributes, in `order_by` order. Pages at the server's own page size (a stable
    order is what makes paging safe) and raises unless the total matches the layer's row count, so a
    truncated or shifting result never reaches a file."""
    query_url = layer_url.rstrip("/") + "/query"
    expected = _get_json(query_url, {"where": "1=1", "returnCountOnly": "true", "f": "json"}).get("count")
    rows = []
    while True:
        body = _get_json(query_url, {"where": "1=1", "outFields": out_fields, "orderByFields": order_by,
                                     "returnGeometry": "false", "resultOffset": len(rows), "f": "json"})
        features = body.get("features")
        if features is None:
            raise RuntimeError(f"ArcGIS query for {layer_url} returned no 'features'")
        rows.extend(feature["attributes"] for feature in features)
        if not body.get("exceededTransferLimit"):
            break
        if not features:
            raise RuntimeError(f"ArcGIS query for {layer_url} reports more rows but returned none")
    if len(rows) != expected:
        raise RuntimeError(f"ArcGIS query for {layer_url} returned {len(rows)} rows, the layer reports {expected}")
    return rows
