# Read a PUBLIC Power BI report ("Publish to web", an app.powerbi.com/view?r=... link) the way its
# own page does: fetch the report definition, then replay a chart's stored query and decode the
# answer. Plain JSON over HTTP -- no Selenium -- so this module imports anywhere.
#
# !! This module only ever REPLAYS a query the report itself ships for one of its charts, unchanged. !!
# That is exactly what a visitor's browser sends, so the result is what the published page displays
# (its filters, its suppression of small counts). There is deliberately no way to send a query of our
# own: a public report's data endpoint will often answer questions the page never asks -- e.g. the
# row-level table behind an aggregated chart -- and that is not data its publisher chose to release.
#
# open_report() is two requests (the embed page, for the cluster address; then the definition) and is
# all a scraper needs for its "anything new?" check: last_refresh_date() reads the definition.

import base64
import dataclasses
import datetime
import json
import re
from urllib.parse import parse_qs, urlparse

import urllib3

_TIMEOUT = urllib3.Timeout(connect=30, read=120)
_CLUSTER = re.compile(r"resolvedClusterUri\s*=\s*'([^']+)'")
_ROW_KEYS = {"S", "C", "R", "Ø"}


@dataclasses.dataclass(frozen=True)
class Report:
    api: str            # the cluster's API root, e.g. https://wabi-canada-central-b-primary-api.analysis.windows.net
    key: str            # the public resource key from the embed link
    definition: dict    # models + exploration (pages, charts and their stored queries)

    @property
    def model(self):
        return self.definition["models"][0]

    @property
    def exploration(self):
        return self.definition["exploration"]


def _request(method, url, headers=None, body=None):
    http = urllib3.PoolManager(retries=urllib3.Retry(total=1, backoff_factor=5))
    response = http.request(method, url, headers=headers or {}, body=body, timeout=_TIMEOUT)
    if response.status != 200:
        raise RuntimeError(f"Power BI request failed: HTTP {response.status} for {url}")
    return response.data


def resource_key(embed_url):
    """The public resource key inside an app.powerbi.com/view?r=<token> link."""
    token = (parse_qs(urlparse(embed_url).query).get("r") or [""])[0]
    try:
        return json.loads(base64.b64decode(token + "=" * (-len(token) % 4)))["k"]
    except (ValueError, KeyError, TypeError) as exc:
        raise RuntimeError(f"not a Power BI publish-to-web link: {embed_url}") from exc


def open_report(embed_url):
    key = resource_key(embed_url)
    page = _request("GET", embed_url).decode("utf-8", errors="replace")
    cluster = _CLUSTER.search(page)
    if cluster is None:
        raise RuntimeError("the Power BI embed page no longer names its cluster (resolvedClusterUri)")
    api = cluster.group(1).replace("-redirect.", "-api.").rstrip("/")
    definition = json.loads(_request("GET", f"{api}/public/reports/{key}/modelsAndExploration?preferReadOnlySession=true",
                                     headers={"X-PowerBI-ResourceKey": key, "Accept": "application/json"}))
    if not definition.get("models") or "exploration" not in definition:
        raise RuntimeError("the Power BI report definition has no model or pages")
    return Report(api, key, definition)


def _iso_date(text):
    return datetime.datetime.fromisoformat(text[:19]).date()


def last_refresh_date(report):
    """The later of the dataset's last refresh and the report's last edit, as a (UTC) date. Raises when
    neither is reported: "unchanged" must never be the answer to "could not tell"."""
    stamps = [report.model.get("LastRefreshTime"), (report.exploration.get("report") or {}).get("lastUpdatedTime")]
    dates = []
    for stamp in stamps:
        try:
            dates.append(_iso_date(stamp))
        except (TypeError, ValueError):
            continue
    if not dates:
        raise RuntimeError("the Power BI report reports no LastRefreshTime / lastUpdatedTime")
    return max(dates)


def _config(container):
    try:
        return json.loads(container.get("config") or "{}")
    except ValueError:
        return {}


def _projections(config):
    projections = (config.get("singleVisual") or {}).get("projections") or {}
    return {role: [item.get("queryRef") for item in items] for role, items in projections.items()}


def find_visual(report, section_name, projections):
    """The one chart on a page whose fields match `projections` ({role: [field, ...]} -- every role
    listed must match exactly; roles not listed are ignored). Charts are found by what they show, not
    by their internal id, so a chart the publisher rebuilds is still found. Raises unless exactly one
    matches."""
    section = next((s for s in report.exploration.get("sections", []) if s.get("name") == section_name), None)
    if section is None:
        pages = ", ".join(f"{s.get('name')} ({s.get('displayName')})" for s in report.exploration.get("sections", []))
        raise RuntimeError(f"Power BI page {section_name} not found; the report has: {pages}")
    matches = [container for container in section.get("visualContainers", [])
               if all(_projections(_config(container)).get(role) == fields for role, fields in projections.items())]
    if len(matches) != 1:
        raise RuntimeError(f"expected one chart showing {projections} on page {section_name}, found {len(matches)}")
    return matches[0]


def visual_title(container):
    """The chart's fixed title text, or None when it has none (or computes it from a measure)."""
    try:
        text = _config(container)["singleVisual"]["vcObjects"]["title"][0]["properties"]["text"]["expr"]["Literal"]["Value"]
    except (KeyError, IndexError, TypeError):
        return None
    return literal(text)


def literal(value):
    """A Power BI typed literal as a Python value: "9L" -> 9, "1.5D" -> 1.5, "'text'" -> "text",
    "''" / "null" -> None. Anything else (already a number, None, plain text) is returned as it is."""
    if not isinstance(value, str):
        return value
    text = value.strip()
    if text in ("''", "null", ""):
        return None
    if len(text) >= 2 and text[0] == text[-1] == "'":
        return text[1:-1].replace("''", "'")
    if re.fullmatch(r"-?\d+L", text):
        return int(text[:-1])
    if re.fullmatch(r"-?\d+(\.\d+)?([eE][-+]?\d+)?[DM]", text):
        return float(text[:-1])
    return value


def decode_rows(data):
    """A query result's rows as [{field name: value}]. Power BI's row format is compressed: each row
    lists only the values that are new ("C"); bit i of "R" means column i repeats the row above, bit
    i of "Ø" means it is null; a column with a dictionary ("DN") holds an index into it. Raises on an
    incomplete (sampled / paged) result or a shape this decoder does not know -- never a guess."""
    names = {select["Value"]: select.get("Name", select["Value"])
             for select in data["descriptor"]["Select"] if "Value" in select}
    shapes = data["dsr"].get("DS")
    if not shapes:
        raise RuntimeError(f"Power BI query returned no data shape: {json.dumps(data['dsr'])[:300]}")
    shape = shapes[0]
    if not shape.get("IC", True) or "RT" in shape:
        raise RuntimeError("Power BI returned an incomplete (sampled or paged) result")
    dictionaries = shape.get("ValueDicts") or {}
    # The rows sit in PH[0].DM0. An answer without that list is a shape this decoder does not know,
    # not a table with no rows (an empty table still carries an empty DM0).
    groups = shape.get("PH")
    if not groups or "DM0" not in groups[0]:
        raise RuntimeError(f"Power BI result has no row list (PH[0].DM0): keys {sorted(shape)}")
    rows, schema, previous = [], None, None
    for row in groups[0]["DM0"]:
        unknown = set(row) - _ROW_KEYS
        if unknown:
            raise RuntimeError(f"Power BI row has a shape this decoder does not handle: {sorted(unknown)}")
        schema = row.get("S", schema)
        if schema is None:
            raise RuntimeError("Power BI result has no column schema")
        fresh, repeat, null, values = iter(row.get("C", [])), row.get("R", 0), row.get("Ø", 0), []
        for index, column in enumerate(schema):
            if repeat >> index & 1:
                if previous is None:
                    raise RuntimeError("Power BI row repeats a value with no row above it")
                value = previous[index]
            elif null >> index & 1:
                value = None
            else:
                try:
                    value = next(fresh)
                except StopIteration:
                    raise RuntimeError("Power BI row has fewer values than columns") from None
                if "DN" in column and isinstance(value, int) and not isinstance(value, bool):
                    value = dictionaries[column["DN"]][value]
            values.append(value)
        if next(fresh, _ROW_KEYS) is not _ROW_KEYS:   # any left-over value, whatever it is
            raise RuntimeError("Power BI row has more values than columns")
        previous = values
        rows.append({names.get(column["N"], column["N"]): value for column, value in zip(schema, values)})
    return rows


def query_visual(report, container):
    """Replay the chart's own stored query, exactly as the report ships it, and return its rows."""
    name = _config(container).get("name")
    try:
        stored = json.loads(container["query"])
    except (KeyError, TypeError, ValueError) as exc:
        raise RuntimeError(f"Power BI chart {name} has no stored query") from exc
    body = {"version": "1.0.0", "cancelQueries": [], "modelId": report.model["id"],
            "queries": [{"Query": stored, "QueryId": "",
                         "ApplicationContext": {"DatasetId": report.model["dbName"],
                                                "Sources": [{"ReportId": report.exploration["report"]["objectId"],
                                                             "VisualId": name}]}}]}
    answer = json.loads(_request("POST", f"{report.api}/public/reports/querydata?synchronous=true",
                                 headers={"X-PowerBI-ResourceKey": report.key,
                                          "Content-Type": "application/json;charset=UTF-8"},
                                 body=json.dumps(body).encode("utf-8")))
    try:
        data = answer["results"][0]["result"]["data"]
    except (KeyError, IndexError, TypeError) as exc:
        raise RuntimeError(f"Power BI query for chart {name} returned no result: {json.dumps(answer)[:300]}") from exc
    return decode_rows(data)
