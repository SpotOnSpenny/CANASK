"""data_scraping.scraping_utilities.web: plain HTTP for the scrapers that need no browser."""
import pytest

from data_scraping.scraping_utilities import web


class FakeResponse:
    def __init__(self, status=200, body=b""):
        self.status, self.data, self._body = status, body, body
        self.released = self.closed = False

    def stream(self, size):
        for start in range(0, len(self._body), 4):
            yield self._body[start:start + 4]

    def read(self, size):
        return self._body[:size]

    def release_conn(self):
        self.released = True

    def close(self):
        self.closed = True


class FakePool:
    def __init__(self, response):
        self.response, self.calls = response, []

    def request(self, method, url, **kwargs):
        self.calls.append((method, url, kwargs))
        return self.response


def test_get_returns_the_body_and_passes_the_query_fields():
    http = FakePool(FakeResponse(body=b"hello"))
    assert web.get("https://example.org/x", fields={"a": 1}, http=http) == b"hello"
    method, url, kwargs = http.calls[0]
    assert (method, url, kwargs["fields"]) == ("GET", "https://example.org/x", {"a": 1})


@pytest.mark.parametrize("call", [
    lambda http: web.get("https://example.org/x", http=http),
    lambda http: web.get_json("https://example.org/x", http=http),
    lambda http: web.post_json("https://example.org/x", {}, http=http),
    lambda http: web.read_start("https://example.org/x", 10, http=http),
])
def test_anything_but_200_is_a_failure(call):
    with pytest.raises(RuntimeError, match="HTTP 403"):
        call(FakePool(FakeResponse(status=403, body=b"{}")))


def test_post_json_sends_json_and_reads_json():
    http = FakePool(FakeResponse(body=b'{"ok": true}'))
    assert web.post_json("https://example.org/x", [{"id": 1}], http=http) == {"ok": True}
    kwargs = http.calls[0][2]
    assert kwargs["body"] == '[{"id": 1}]' and kwargs["headers"]["Content-Type"] == "application/json"


def test_download_streams_to_the_file_and_frees_the_connection(tmp_path):
    response = FakeResponse(body=b"0123456789")
    path = tmp_path / "big.bin"
    web.download("https://example.org/big", str(path), http=FakePool(response))
    assert path.read_bytes() == b"0123456789" and response.released


def test_a_failed_download_writes_nothing(tmp_path):
    response = FakeResponse(status=500)
    with pytest.raises(RuntimeError, match="HTTP 500"):
        web.download("https://example.org/big", str(tmp_path / "big.bin"), http=FakePool(response))
    assert not (tmp_path / "big.bin").exists() and response.released


def test_read_start_takes_only_the_first_bytes_then_hangs_up():
    response = FakeResponse(body=b"0123456789")
    assert web.read_start("https://example.org/big", 4, http=FakePool(response)) == b"0123" and response.closed
