"""A stand-in for a SAS Visual Analytics site, for tests of the reader (sasva.py) and of the sources
built on it: it answers the guest sign-in, the report definition and each query, and records what
it was asked. CONTENT is the real Alberta report definition saved on 2026-12-21."""
import json
import os

FIXTURES = os.path.join(os.path.dirname(__file__), "fixtures")


def load(name):
    with open(os.path.join(FIXTURES, name), encoding="utf-8") as handle:
        return json.load(handle)


CONTENT = load("sasva_alberta_definition.json")

URL = ("https://health.example/SASVisualAnalytics/?reportUri=%2Freports%2Freports%2Fabc-123"
       "&sectionIndex=0&sso_guest=true")
BASE = "https://health.example"


class FakeResponse:
    def __init__(self, status=200, body=None, headers=None, history=()):
        self.status_code, self._body, self.headers, self.history = status, body, headers or {}, list(history)

    def json(self):
        if self._body is None:
            raise ValueError("no JSON here")
        return self._body


def sas_result(variables, rows, status="success", modified="2026-11-29T14:35:51.099Z", available=None,
               indexed=True, messages=None):
    """One query result in the service's own shape. variables: [(label, query item, "text"|"number")].
    `indexed`: text cells are positions in a string table (what the service does for a long answer);
    False = the text itself (what it does for a short one). An answer with more rows `available`
    than it holds is flagged the way the service flags it: status "warning", message dataTruncated."""
    if status not in ("success", "warning"):
        return {"@element": "Result", "status": status, "data": {"rowCount": 0, "availableRowCount": 0},
                "messages": [{"messageText": {"value": "An error occurred."}}]}
    strings = sorted({row[i] for row in rows for i, v in enumerate(variables) if v[2] == "text" and row[i] is not None})
    result = {"@element": "Result", "status": status, "tableDateModified": modified,
              "variables": [{"label": label, "ref": ref, "varname": ref, "column": f"c{i}", "format": "BEST12."}
                            for i, (label, ref, _) in enumerate(variables)],
              "columns": [{"@element": "StringColumn" if kind == "text" else "NumericColumn", "colname": f"c{i}"}
                          for i, (_, _, kind) in enumerate(variables)],
              "data": {"rowCount": len(rows), "availableRowCount": len(rows) if available is None else available,
                       "indexed": bool(indexed and rows)}}
    if available is not None and available > len(rows) and messages is None:
        result["status"] = "warning"
        messages = [("dataTruncated", f"Only {len(rows):,} rows of the data appear.")]
    if messages:
        result["messages"] = [{"@element": "Message", "messageKey": key, "messageLevel": "warning",
                               "messageText": {"@element": "MessageText", "value": text}} for key, text in messages]
    if rows:
        result["data"]["valueList"] = [
            [(strings.index(row[i]) if indexed and kind == "text" and row[i] is not None else row[i]) for row in rows]
            for i, (_, _, kind) in enumerate(variables)]
        if indexed:
            result["stringTable"] = {"valueList": strings}
    return result


class FakeSite:
    """`answer(query, expressions)` returns a result (sas_result) or a whole FakeResponse."""

    def __init__(self, answer=None, content=CONTENT):
        self.answer = answer or (lambda query, expressions: sas_result([("N", "bi1", "number")], [(1.0,)]))
        self.content, self.calls, self.jobs, self.headers = content, [], [], {}
        self.sign_ins = 0

    def get(self, url, **kwargs):
        self.calls.append(("GET", url, kwargs))
        if url == URL:
            self.sign_ins += 1
            return FakeResponse()
        if url == BASE + "/reports/reports/abc-123/content":
            return FakeResponse(body=self.content)
        if url == BASE + "/reportData/":
            return FakeResponse(headers={"X-CSRF-HEADER": "X-CSRF-TOKEN", "X-CSRF-TOKEN": f"token-{self.sign_ins}"})
        return FakeResponse(status=404)

    def post(self, url, **kwargs):
        self.calls.append(("POST", url, kwargs))
        if url == BASE + "/reportData/executors":
            return FakeResponse(status=201, body={"id": f"executor-{self.sign_ins}"})
        if url == BASE + "/reportData/jobs":
            body = json.loads(kwargs["data"])
            request = body["sasReportState"]["data"]["queryRequests"][0]
            expressions = [e["containedValue"] for e in request.get("expressions", [])]
            self.jobs.append({"query": request["data"], "expressions": expressions, "body": body,
                              "params": kwargs.get("params"), "headers": kwargs.get("headers")})
            answer = self.answer(request["data"], expressions)
            if isinstance(answer, FakeResponse):
                return answer
            return FakeResponse(status=201, body={"state": "completed", "results": {
                "content": json.dumps({"@element": "SASReport", "results": [answer] if isinstance(answer, dict) else answer})}})
        return FakeResponse(status=404)


def ref(query, item):
    """The name a stored query gives a data source field (what an answer's variables are keyed by)."""
    stored = next(q for q in CONTENT["dataDefinitions"] if q["name"] == query)
    return next(i["name"] for i in stored["businessItems"] if i.get("base") == item)


def offers(prompt, values, **kwargs):
    """The answer of a dropdown's own query: the values it offers."""
    kind = "number" if values and isinstance(values[0], float) else "text"
    return sas_result([(prompt.column, ref(prompt.query, prompt.item), kind)], [(v,) for v in values], **kwargs)
