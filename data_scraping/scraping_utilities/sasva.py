# Read a SAS Visual Analytics report that is open to guests (a healthanalytics.alberta.ca
# /SASVisualAnalytics/?reportUri=... link) the way its own page does: fetch the report definition,
# then replay each chart's stored query once per combination of the choices its dropdowns offer, and
# decode the answers. Plain JSON over HTTP -- no Selenium, no pandas -- so this module imports anywhere.
# (The page draws its tables on a <canvas>, so there is nothing to read in the page itself.)
#
# !! This module only ever REPLAYS a query the report stores for one of its charts or dropdowns,     !!
# !! filtered the one way the page filters it: eq(<a dropdown's field>, <a value that dropdown's own  !!
# !! query returned>).                                                                               !!
# That is what a visitor's browser sends as they click through the dropdowns, so the result is what
# the published page can display. There is deliberately no way to send a query or a filter of our
# own, and nothing here reads the source tables directly: they may hold more than the page shows,
# and that is not data its publisher chose to release. Same rule as powerbi.py.
#
# Definition is the pure half (which charts a report has, which dropdowns filter each one and in
# what order); Report is a signed-in session that asks.

import copy
import dataclasses
import datetime
import json
import math
import re
import time
from urllib.parse import parse_qs, urlparse

PAUSE_SECONDS = 0.2       # between queries: one at a time, never a burst
RETRY_SECONDS = 5         # before the one second try after a dropped connection
MAX_REQUESTS = 20000      # per opened report; a dashboard change that multiplies the combinations stops here
_TIMEOUT = (30, 120)
# The site tells a browser from an API client by the client's name: one that does not start with
# "Mozilla" gets a 401 asking for an API token, a browser-style one is taken through the guest
# sign-in the public link is for. So the reader says, truthfully, that it is a browser-compatible
# client that collects data. No contact details in any header. If a site ever turns this client
# away with a challenge, that is a decision to respect, not something to work around here.
USER_AGENT = "Mozilla/5.0 (compatible; data-collection)"
_NAME = re.compile(r"\b(?:bi|gr)\d+\b")

CHART_KINDS = ("Graph", "Table", "Crosstab")
_IGNORED_KINDS = ("Text", "Image")
_SINGLE_SELECT = ("ComboBox", "LinkBar")
_DATA_KEYS = ("dataList", "data")
_AUTOMATIC = "oneWayFilter"


def _moment(text):
    """A timestamp of the service's ("2026-12-17T20:57:09Z") as an aware datetime, in UTC. Which
    calendar day that falls on depends on where the publisher is, so that is left to the caller."""
    return datetime.datetime.fromisoformat(text.replace("Z", "+00:00")).astimezone(datetime.timezone.utc)


class NotUnderstood(RuntimeError):
    """The report holds something this reader has no rule for. Raised instead of guessing: a
    dashboard that changes shape must stop the run, not produce a quietly thinner file."""


class QueryFailed(RuntimeError):
    """The service ran a query and reported a failure (it still answers HTTP 201)."""


@dataclasses.dataclass(frozen=True)
class Answer:
    columns: tuple          # the labels the page shows
    items: tuple            # the data source field behind each column (None for one the query computes)
    formats: tuple          # each column's SAS format, e.g. "COMMA12."
    rows: list              # tuples; text as text, whole numbers as int, a missing value as None
    table_modified: object  # when the source table was last loaded (None if the answer does not say)
    truncated: bool         # the service held rows back


@dataclasses.dataclass(frozen=True)
class Table:
    """Everything one chart can show: a column per dropdown, then the chart's own columns."""
    columns: tuple
    formats: tuple          # the SAS format of each column (None for a dropdown column)
    dropdowns: tuple        # the columns a dropdown decides (one the chart shows itself keeps the chart's name)
    rows: list
    table_modified: object


@dataclasses.dataclass(frozen=True)
class Prompt:
    """A dropdown or button bar."""
    element: str        # its id in the report, e.g. "ve8417"
    source: str         # the data source its values come from, e.g. "ds8280"
    item: str           # the data source field it filters on, e.g. "bi8282"
    column: str         # that field's label, e.g. "Drug group"
    query: str          # the stored query that lists the values it offers
    required: bool      # False: it opens unset, and the page then sends no filter for it
    after: tuple        # the dropdowns (element ids) whose choices filter the values it offers


@dataclasses.dataclass(frozen=True)
class Chart:
    element: str
    kind: str           # one of CHART_KINDS
    page: str
    title: str | None
    source: str
    table: str          # the source table's label, e.g. "1.DEATHS OVERVIEW"
    query: str
    prompts: tuple      # the dropdowns that filter it, in the order the page writes their filters
                        # (cascade() gives the order to choose them in)

    def cascade(self):
        """The chart's dropdowns in an order where each comes after the ones that filter it."""
        ordered, waiting = [], list(self.prompts)
        while waiting:
            chosen = {p.element for p in ordered}
            ready = next(p for p in waiting if all(e in chosen for e in p.after))
            ordered.append(ready)
            waiting.remove(ready)
        return tuple(ordered)


def _placed(node, found=None):
    """The element ids a page places, in the order the definition lists them."""
    found = [] if found is None else found
    if isinstance(node, dict):
        if node.get("@element") == "Visual" and "ref" in node:
            found.append(node["ref"])
        for value in node.values():
            _placed(value, found)
    elif isinstance(node, list):
        for value in node:
            _placed(value, found)
    return found


def _items(node, found=None):
    """Every field of a data source by name (folders can nest)."""
    found = {} if found is None else found
    if isinstance(node, dict):
        if str(node.get("name", "")).startswith("bi"):
            found[node["name"]] = node
        for value in node.values():
            _items(value, found)
    elif isinstance(node, list):
        for value in node:
            _items(value, found)
    return found


def _text(node, found=None):
    found = [] if found is None else found
    if isinstance(node, dict):
        if node.get("@element") == "TextString":
            found.append(node.get("text", ""))
        for value in node.values():
            _text(value, found)
    elif isinstance(node, list):
        for value in node:
            _text(value, found)
    return found


class Definition:
    """What a report definition says about its charts. No network."""

    def __init__(self, content):
        self.content = content
        self.elements = {e["name"]: e for e in content["visualElements"]}
        self.queries = {q["name"]: q for q in content["dataDefinitions"]}
        self.sources = {s["name"]: s for s in content["dataSources"]}
        self.items = {name: _items(source.get("businessItemFolder", {})) for name, source in self.sources.items()}
        self._prompt_definitions = {p["name"]: p for p in content.get("promptDefinitions", [])}
        self._links = self._filter_links()
        self._orders = {state.get("section"): state.get("autoInteractionSelectionOrderList", [])
                        for state in content.get("sasReportState", {}).get("view", {}).get("sections", [])}
        if any(self.elements.get(ref, {}).get("@element") == "Prompt" for ref in _placed(content["view"].get("header"))):
            raise NotUnderstood("the report has a dropdown in its own header (one that filters every page)")
        self.charts = tuple(chart for page in content["view"]["sections"] for chart in self._page_charts(page))

    @property
    def modified(self):
        """When the report itself was last edited."""
        return _moment(self.content["dateModified"])

    def _filter_links(self):
        """{target element: [source element, ...]} for the links the report spells out. A link from
        a Text element is a navigation link from the contents page, not a filter on what is shown."""
        links = {}
        for interaction in self.content.get("interactions", []):
            refs = interaction.get("elementReferenceList", [])
            sources = [r["ref"] for r in refs if r.get("purpose") == "source"]
            targets = [r["ref"] for r in refs if r.get("purpose") == "target"]
            kinds = {self.elements.get(ref, {}).get("@element") for ref in sources}
            if kinds <= {"Text"}:
                continue
            for target in targets:
                if kinds != {"Prompt"} or interaction.get("type") != "filter" or len(sources) != 1:
                    raise NotUnderstood(f"{target} is the target of a link this reader has no rule for "
                                        f"(type {interaction.get('type')!r} from {sorted(map(str, kinds))})")
                links.setdefault(target, []).append(sources[0])
        return links

    def _query_of(self, element):
        """The one stored query a chart draws from."""
        extra = [key for key in element if "data" in key.lower() and key not in _DATA_KEYS]
        if extra:
            raise NotUnderstood(f"{element['name']} carries data under {extra[0]!r}, which this reader does not know")
        names = list(element.get("dataList", [])) + ([element["data"]] if element.get("data") else [])
        if len(names) != 1:
            raise NotUnderstood(f"{element['name']} has {len(names)} queries; this reader expects one per chart")
        return names[0]

    def _prompt(self, element, after):
        if element.get("promptVisual", {}).get("@element") not in _SINGLE_SELECT:
            raise NotUnderstood(f"{element['name']} is a {element.get('promptVisual', {}).get('@element')!r} control; "
                                "this reader only knows single-choice dropdowns and button bars")
        definition = self._prompt_definitions[element["ref"]]
        query = self.queries[definition["data"]]
        aliases = {item["name"]: item for item in query.get("businessItems", [])}
        item = aliases[definition["valueItem"]].get("base")
        field = self.items[query["source"]].get(item)
        if field is None:
            raise NotUnderstood(f"{element['name']} filters on a field its data source does not list")
        return Prompt(element["name"], query["source"], item, field.get("label") or field.get("xref") or item,
                      query["name"], bool(definition.get("constraint", {}).get("required")), tuple(after))

    def _page_charts(self, page):
        label = page.get("label") or page.get("name")
        placed = _placed(page)
        for ref in placed:
            kind = self.elements[ref]["@element"]
            if kind not in CHART_KINDS + _IGNORED_KINDS + ("Prompt",):
                raise NotUnderstood(f"{ref} on page {label!r} is a {kind!r}, which this reader has no rule for")
        controls = [ref for ref in placed if self.elements[ref]["@element"] == "Prompt"]
        mode = page.get("autoInteractionMode")
        if mode not in (None, _AUTOMATIC):
            raise NotUnderstood(f"page {label!r} links its controls by {mode!r}, which this reader has no rule for")

        if mode == _AUTOMATIC:
            # Every dropdown filters what comes after it in the order the report stores, for
            # whatever shares its data source.
            order = [ref for ref in self._orders.get(page.get("name"), []) if ref in controls]
            missing = [ref for ref in controls if ref not in order]
            if missing:
                raise NotUnderstood(f"page {label!r} stores no cascade position for dropdown {missing[0]}")
            sources = {ref: self.queries[self._prompt_definitions[self.elements[ref]["ref"]]["data"]]["source"]
                       for ref in order}
            before = {ref: [other for other in order[:position] if sources[other] == sources[ref]]
                      for position, ref in enumerate(order)}
        else:
            order = self._linked_order(controls, label)
            before = {ref: list(self._links.get(ref, [])) for ref in order}
        prompts = {ref: self._prompt(self.elements[ref], before[ref]) for ref in order}

        for ref in placed:
            element = self.elements[ref]
            if element["@element"] not in CHART_KINDS:
                if any(key in element for key in _DATA_KEYS) and element["@element"] != "Prompt":
                    raise NotUnderstood(f"{ref} on page {label!r} is a {element['@element']!r} that draws from data")
                continue
            query = self.queries[self._query_of(element)]
            if mode == _AUTOMATIC:
                mine = [p for p in prompts.values() if p.source == query["source"]]
                mine += [prompts[s] for s in self._links.get(ref, []) if prompts[s] not in mine]
            else:
                mine = [prompts[source] for source in self._links.get(ref, [])]
            elements = {p.element for p in mine}
            for prompt in mine:
                if prompt.source != query["source"]:
                    raise NotUnderstood(f"{ref} is filtered by {prompt.element}, which reads another data source")
                loose = [other for other in prompt.after if other not in elements]
                if loose:
                    raise NotUnderstood(f"{ref} is filtered by {prompt.element}, whose values depend on {loose[0]}, "
                                        f"which does not filter {ref} itself")
            title = " ".join(" ".join(_text(element.get("title"))).split()) or None
            yield Chart(ref, element["@element"], label, title, query["source"],
                        self.sources[query["source"]].get("label") or query["source"], query["name"], tuple(mine))

    def _linked_order(self, controls, label):
        """A page that spells its links out: a dropdown comes after the ones that filter it."""
        order, waiting = [], list(controls)
        while waiting:
            ready = [ref for ref in waiting if all(source in order for source in self._links.get(ref, []))]
            if not ready:
                raise NotUnderstood(f"the dropdowns on page {label!r} filter each other in a circle")
            order.append(ready[0])
            waiting.remove(ready[0])
        return order


# ---- asking ------------------------------------------------------------------------------------------

class Report:
    """A signed-in guest session on one report."""

    def __init__(self, url, session):
        link = urlparse(url)
        report_uri = (parse_qs(link.query).get("reportUri") or [""])[0]
        if not report_uri.startswith("/reports/reports/"):
            raise RuntimeError(f"not a SAS Visual Analytics report link (no reportUri): {url}")
        self.url, self.session = url, session
        session.headers["User-Agent"] = USER_AGENT
        self.base = f"{link.scheme}://{link.netloc}"
        self.requests = 0
        self._jobs = 0
        self._offered = {}      # (dropdown, the choices before it) -> the values it offers
        self._sign_in()
        self.definition = Definition(self._get(self.base + report_uri + "/content",
                                               headers={"Accept": "application/vnd.sas.report.content+json"}).json())
        self._start()

    @property
    def charts(self):
        return self.definition.charts

    @property
    def modified(self):
        return self.definition.modified

    def _count(self):
        if self.requests >= MAX_REQUESTS:
            raise RuntimeError(f"stopped after {MAX_REQUESTS} requests to {self.base}: far more than this report should need")
        self.requests += 1

    def _get(self, url, headers=None):
        self._count()
        response = self.session.get(url, headers=headers or {}, timeout=_TIMEOUT)
        if response.status_code != 200:
            raise RuntimeError(f"request failed: HTTP {response.status_code} for {url}")
        return response

    def _sign_in(self):
        """Opening the report link signs a guest in (the session keeps the cookies)."""
        self._get(self.url)

    def _start(self):
        """The token every POST must carry, and an executor to run queries on."""
        headers = self._get(self.base + "/reportData/").headers
        token = headers.get("X-CSRF-TOKEN")
        if not token:
            raise RuntimeError("the report data service gave no CSRF token")
        self._headers = {headers.get("X-CSRF-HEADER", "X-CSRF-TOKEN"): token}
        self._count()
        response = self.session.post(self.base + "/reportData/executors", data="null", timeout=_TIMEOUT,
                                     headers={**self._headers, "Content-Type": "application/json"})
        if response.status_code != 201:
            raise RuntimeError(f"could not start a query executor: HTTP {response.status_code}")
        self._executor = response.json()["id"]

    def _post_job(self, query, body):
        for last_try in (False, True):
            self._count()
            self._jobs += 1
            time.sleep(PAUSE_SECONDS)
            try:
                return self.session.post(
                    self.base + "/reportData/jobs", data=json.dumps(body), timeout=_TIMEOUT,
                    params={"indexStrings": "true", "embeddedData": "true", "executorId": self._executor, "wait": 30,
                            "jobId": f"{self._executor}_c{self._jobs}", "sequence": self._jobs, "dataDefinitions": query},
                    headers={**self._headers, "Content-Type": "application/vnd.sas.report.query+json",
                             "Accept": "application/vnd.sas.report.data.job+json"})
            except OSError:      # a dropped connection or a timeout (requests' errors are OSErrors)
                # A full pull is thousands of requests; one drop must not throw the rest away. The
                # query only reads, so asking once more is safe. A second drop ends the run.
                if last_try:
                    raise
                time.sleep(RETRY_SECONDS)

    def _job(self, query, body):
        response = self._post_job(query, body)
        if response.status_code != 201 or response.history:
            # Signed out part-way (a long pull outlives the guest session): sign in again, once.
            self._sign_in()
            self._start()
            response = self._post_job(query, body)
            if response.status_code != 201 or response.history:
                raise RuntimeError(f"query {query} was refused twice: HTTP {response.status_code}"
                                   + (" after a redirect to the sign-in" if response.history else ""))
        job = response.json()
        if job.get("state") != "completed" or "results" not in job:
            raise RuntimeError(f"query {query} did not finish: state {job.get('state')!r}")
        return json.loads(job["results"]["content"])


def open_report(url, session=None):
    """Sign in to the report behind `url` as a guest and read its definition. `session` is for tests;
    by default a requests.Session, which keeps the sign-in cookies across the redirects."""
    if session is None:
        import requests
        session = requests.Session()
    return Report(url, session)


def _names(node):
    return set(_NAME.findall(json.dumps(node)))


def _literal(prompt, value):
    """How the page writes a chosen value. Anything it would have to escape is refused: the escape
    rule is not known, and a guessed one could ask for something else."""
    if isinstance(value, str) and "'" not in value and "\\" not in value:
        return f"'{value}'"
    if (isinstance(value, (int, float)) and not isinstance(value, bool)
            and math.isfinite(value) and float(value).is_integer()):
        return str(int(value))      # a year; a figure with decimals may not survive being written out
    raise NotUnderstood(f"dropdown {prompt.element} ({prompt.column}) offers the value {value!r}, "
                        "which this reader cannot write as a filter")


def _body(definition, query_name, filters):
    """The request the page sends for one stored query: the query, the fields of its data source
    that it mentions, the groupings those need, and one eq() per chosen dropdown value."""
    expressions = [f"eq(${{{prompt.item}}},{_literal(prompt, value)})" for prompt, value in filters]
    stored = definition.queries[query_name]
    query = {key: copy.deepcopy(value) for key, value in stored.items() if key != "status"}
    rest = {key: value for key, value in query.items() if key != "businessItems"}
    items = query.get("businessItems", [])
    # The page leaves out a query item that nothing else in the query mentions.
    query["businessItems"] = [
        item for item in items
        if item["name"] in _names(rest) or item["name"] in _names([other for other in items if other is not item])]

    source = definition.sources[stored["source"]]
    fields, groupings = definition.items[stored["source"]], {g["name"]: g for g in definition.content.get("groupings", [])}
    wanted = (_names(query) | {prompt.item for prompt, _ in filters}) & set(fields)
    used_groupings = set()
    while True:      # a grouped or calculated field brings in the fields and the grouping it is built from
        mentioned = set().union(*(_names(fields[name]) for name in wanted)) if wanted else set()
        used_groupings |= mentioned & set(groupings)
        mentioned |= set().union(*(_names(groupings[name]) for name in used_groupings)) if used_groupings else set()
        more = (mentioned & set(fields)) - wanted
        if not more:
            break
        wanted |= more
    trimmed = dict(source)
    trimmed["businessItemFolder"] = {**source["businessItemFolder"],
                                     "items": [f for f in source["businessItemFolder"]["items"] if f["name"] in wanted]}
    request = {"@element": "queryRequest", "data": query_name, "dataLevel": "custom"}
    if expressions:
        request["expressions"] = [{"@element": "expression", "type": "filter", "dataStage": "detail",
                                   "containedValue": expression} for expression in expressions]
    body = {"@element": "SASReport", "xmlns": definition.content.get("xmlns"),
            "nextUniqueNameIndex": definition.content.get("nextUniqueNameIndex"),
            "dataDefinitions": [query], "dataSources": [trimmed],
            "customSorts": definition.content.get("customSorts", []),
            "sasReportState": {"@element": "SASReportState",
                               "data": {"@element": "Data_State", "queryRequests": [request]}}}
    if used_groupings:
        body["groupings"] = [g for g in definition.content["groupings"] if g["name"] in used_groupings]
    return body


def _number(value):
    """A whole number as an int; any other figure to 12 significant digits. The service works
    averages and rates out on each request, and its last digits differ from one run to the next
    (418.66666666666674, then 418.6666666666667): kept whole, the same data would never give the
    same file twice. Twelve digits is far more than anything the dashboard shows."""
    if isinstance(value, float):
        return int(value) if value.is_integer() else float(f"{value:.12g}")
    return value


def _read(definition, query_name, content):
    results = content.get("results", [])
    if len(results) != 1:
        raise NotUnderstood(f"query {query_name} came back with {len(results)} results; this reader expects one")
    result = results[0]
    said = [(m.get("messageKey"), m.get("messageText", {}).get("value", "")) for m in result.get("messages") or []]
    # The service flags an answer it cut short as a "warning" with this one message; any other
    # warning, or a warning that does not say why, is not an answer to build a file from.
    cut_short = result.get("status") == "warning" and bool(said) and all(key == "dataTruncated" for key, _ in said)
    if result.get("status") != "success" and not cut_short:
        raise QueryFailed(f"query {query_name} failed on the service: "
                          f"{'; '.join(text for _, text in said) or result.get('status')}")
    variables, data = result.get("variables", []), result.get("data")
    if not isinstance(data, dict):
        # A longer answer can come as a pointer to a separate file (the page asks for it that way).
        # Read as "no rows" it would leave a hole in the file with nothing to show for it.
        raise NotUnderstood(f"query {query_name} was answered without its rows "
                            f"({'in a separate file' if 'dataFile' in result else 'no data'})")
    kinds = {column["colname"]: column["@element"] for column in result.get("columns", [])}
    strings = (result.get("stringTable") or {}).get("valueList", [])
    indexed = bool(data.get("indexed"))      # a long answer holds positions in the string table, a short one the text
    lists = data.get("valueList", [])
    if lists:
        # The values come one list per column; a variable names the column it reads.
        if not len(lists) == len(kinds) == len(variables):
            raise NotUnderstood(f"query {query_name} answered {len(lists)} lists of values and "
                                f"{len(kinds)} columns for {len(variables)} variables")
        place = {name: position for position, name in enumerate(kinds)}
        for variable in variables:
            if variable.get("column") not in place:
                raise NotUnderstood(f"query {query_name}, column {variable.get('label')!r}: "
                                    "the answer holds no values for it")
        lists = [lists[place[variable["column"]]] for variable in variables]

    def cell(variable, value):
        if value is None:
            return None
        text = kinds.get(variable.get("column")) == "StringColumn"
        if text and indexed and type(value) is int and -1 <= value < len(strings):
            return None if value == -1 else strings[value]      # -1: no value in this row
        if text and not indexed and isinstance(value, str):
            return value
        if not text and isinstance(value, (int, float)) and not isinstance(value, bool):
            return _number(value)
        if not text and value == ".":      # SAS's missing value: the page draws nothing there
            return None
        raise NotUnderstood(f"query {query_name}, column {variable.get('label')!r}: "
                            f"a value this reader cannot read ({value!r})")
    if len({len(column) for column in lists}) > 1:
        raise NotUnderstood(f"query {query_name} answered columns of different lengths")
    rows = [tuple(cell(variable, value) for variable, value in zip(variables, row)) for row in zip(*lists)]
    if data.get("rowCount") != len(rows):
        raise NotUnderstood(f"query {query_name} says it holds {data.get('rowCount')} rows and holds {len(rows)}")
    aliases = {item["name"]: item.get("base") for item in definition.queries[query_name].get("businessItems", [])}
    modified = result.get("tableDateModified")
    return Answer(tuple(v.get("label") or v.get("ref") for v in variables),
                  tuple(aliases.get(v.get("ref")) for v in variables),
                  tuple(v.get("format") for v in variables), rows,
                  _moment(modified) if modified else None,
                  cut_short or data.get("availableRowCount", 0) > data.get("rowCount", 0))


def _ask(report, query_name, filters):
    """Run one stored query. `filters` is ((Prompt, value), ...): a dropdown and a value it offered."""
    body = _body(report.definition, query_name, filters)
    return _read(report.definition, query_name, report._job(query_name, body))


# ---- every combination a chart's dropdowns offer ---------------------------------------------------

def _offered(report, prompt, chosen, by_element):
    """The values a dropdown offers once the dropdowns before it are set as in `chosen`: its own
    stored query, filtered the way the page filters it. Asked once per report."""
    filters = tuple((by_element[element], chosen[element]) for element in prompt.after if element in chosen)
    key = (prompt.element, tuple((p.element, value) for p, value in filters))
    if key not in report._offered:
        answer = _ask(report, prompt.query, filters)
        if prompt.item not in answer.items:
            raise NotUnderstood(f"dropdown {prompt.element} ({prompt.column}): its query does not answer with its own field")
        if answer.truncated:
            raise NotUnderstood(f"dropdown {prompt.element} ({prompt.column}): its list of values came back cut off")
        column = answer.items.index(prompt.item)
        values = list(dict.fromkeys(row[column] for row in answer.rows))
        if not values:
            raise NotUnderstood(f"dropdown {prompt.element} ({prompt.column}) offers no values "
                                f"with {[value for _, value in filters]} chosen before it")
        if any(value is None or (isinstance(value, str) and not value.strip()) for value in values):
            raise NotUnderstood(f"dropdown {prompt.element} ({prompt.column}) offers a blank value")
        report._offered[key] = values
    return report._offered[key]


def _walk(report, chart, walked):
    """(chosen values, answer) for every combination of the `walked` dropdowns, in cascade order.
    A dropdown that is not walked stays unset, as an optional one is when the page opens."""
    by_element = {prompt.element: prompt for prompt in chart.prompts}
    order = [prompt for prompt in chart.cascade() if prompt in walked]

    def step(position, chosen):
        if position == len(order):
            filters = tuple((p, chosen[p.element]) for p in chart.prompts if p.element in chosen)
            yield dict(chosen), _ask(report, chart.query, filters)
            return
        prompt = order[position]
        for value in _offered(report, prompt, chosen, by_element):
            yield from step(position + 1, {**chosen, prompt.element: value})
    yield from step(0, {})


def _sort_key(row):
    return tuple((0, 0) if value is None else (1, value) if isinstance(value, (int, float)) else (2, str(value))
                 for value in row)


def _collect(report, chart, walked):
    """The chart's table over the walked dropdowns, or None if an answer came back cut off."""
    shown = None        # the dropdowns that get a column of their own
    columns = formats = modified = None
    dropdowns = ()
    rows = []
    for chosen, answer in _walk(report, chart, walked):
        if answer.truncated:
            return None
        if columns is None:
            # A dropdown whose field the chart already shows as a column is not written twice.
            shown = [p for p in chart.prompts if p in walked and p.item not in answer.items]
            for prompt in chart.prompts:
                # Left unset, an optional dropdown is only harmless if the chart then shows its
                # field as a column (every location, each on its own rows). Otherwise the chart
                # shows one figure for all of them together and the file would be quietly thinner.
                if prompt not in walked and prompt.item not in answer.items:
                    raise NotUnderstood(f"{chart.element}: dropdown {prompt.element} ({prompt.column}) opens unset "
                                        "and the chart does not show its field; this reader has no rule for that")
            columns = tuple(p.column for p in shown) + answer.columns
            formats = (None,) * len(shown) + answer.formats
            dropdowns = tuple(p.column if p in shown else answer.columns[answer.items.index(p.item)]
                              for p in chart.prompts if p in walked)
            doubled = sorted({name for name in columns if columns.count(name) > 1})
            if doubled:
                raise NotUnderstood(f"{chart.element} would have two columns named {doubled[0]!r}")
            base = answer.columns
        elif answer.columns != base:
            raise NotUnderstood(f"{chart.element} answered different columns for different choices: "
                                f"{base} and {answer.columns}")
        if answer.table_modified and (modified is None or answer.table_modified > modified):
            modified = answer.table_modified
        choices = tuple(chosen[p.element] for p in shown)
        # A row with nothing in any of the chart's columns draws nothing (a crosstab can end in one).
        rows.extend(choices + row for row in answer.rows if any(value is not None for value in row))
    return Table(columns or (), formats or (), dropdowns, sorted(rows, key=_sort_key), modified)


def chart_rows(report, chart):
    """Everything `chart` can show: its stored query once per combination of the choices its
    dropdowns offer, one row per row the page would draw."""
    if chart not in report.charts:
        # Only a chart as the report describes it: a hand-made one could drop a required dropdown
        # or name another stored query, which the page never sends.
        raise ValueError(f"{getattr(chart, 'element', chart)!r} is not one of this report's charts")
    required = [prompt for prompt in chart.prompts if prompt.required]
    table = _collect(report, chart, required)
    if table is None and len(required) < len(chart.prompts):
        # Too much for one answer with the optional dropdowns unset: choose those too, as a visitor would.
        table = _collect(report, chart, list(chart.prompts))
    if table is None:
        raise RuntimeError(f"{chart.element} ({chart.title or chart.page}): an answer came back cut off "
                           "with every dropdown chosen")
    return table


def table_dates(report):
    """{source table: when it was last loaded}, from one answer of one chart per table: the
    cheap "has anything changed?" look."""
    dates = {}
    for chart in report.charts:
        if chart.table in dates:
            continue
        _, answer = next(_walk(report, chart, [prompt for prompt in chart.prompts if prompt.required]))
        if answer.table_modified is None:
            raise RuntimeError(f"{chart.element}: the answer carries no load date for table {chart.table!r}")
        dates[chart.table] = answer.table_modified
    return dates
