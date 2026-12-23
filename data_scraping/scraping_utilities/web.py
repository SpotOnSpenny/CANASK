# Plain HTTP for the scrapers that need no browser: one place for the retry, the timeouts and the
# "anything but 200 is a failure" rule. No Selenium and no pandas, so this imports anywhere.

import json

import urllib3

_TIMEOUT = urllib3.Timeout(connect=30, read=300)
_RETRIES = urllib3.Retry(total=1, backoff_factor=5)


def pool(ssl_context=None):
    """A connection pool. `ssl_context` is for a server whose certificate chain needs help (see
    skPubCentre); every other caller verifies against the default trust store."""
    if ssl_context is not None:
        return urllib3.PoolManager(retries=_RETRIES, ssl_context=ssl_context)
    return urllib3.PoolManager(retries=_RETRIES)


def get(url, *, fields=None, http=None):
    response = (http or pool()).request("GET", url, fields=fields, timeout=_TIMEOUT)
    if response.status != 200:
        raise RuntimeError(f"request failed: HTTP {response.status} for {url}")
    return response.data


def get_json(url, *, fields=None, http=None):
    return json.loads(get(url, fields=fields, http=http))


def post_json(url, payload, *, http=None):
    response = (http or pool()).request("POST", url, body=json.dumps(payload),
                                        headers={"Content-Type": "application/json"}, timeout=_TIMEOUT)
    if response.status != 200:
        raise RuntimeError(f"request failed: HTTP {response.status} for {url}")
    return json.loads(response.data)


def download(url, path, *, http=None):
    """Stream a large response to `path` without holding it in memory."""
    response = (http or pool()).request("GET", url, timeout=_TIMEOUT, preload_content=False)
    try:
        if response.status != 200:
            raise RuntimeError(f"download failed: HTTP {response.status} for {url}")
        with open(path, "wb") as handle:
            for chunk in response.stream(1 << 20):
                handle.write(chunk)
    finally:
        response.release_conn()


def read_start(url, size, *, http=None):
    """The first `size` bytes of a response, then hang up: for a "has anything changed?" look at
    the top of a very large document."""
    response = (http or pool()).request("GET", url, timeout=_TIMEOUT, preload_content=False)
    try:
        if response.status != 200:
            raise RuntimeError(f"request failed: HTTP {response.status} for {url}")
        return response.read(size)
    finally:
        response.close()
