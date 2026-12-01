"""The node:test files under tests/js (client-side logic the Python suite can't see), run from
pytest so they are part of the one suite wherever node is installed. CI's runner has node and
runs `npm ci` first; the Docker test image has neither, so there this skips and `make test-js`
runs them on the host.

Two kinds of file: `*.test.js` need only node; `*.dom.test.js` also need jsdom (package.json's one
dev dependency, installed by `npm ci`)."""
import os
import shutil
import subprocess

import pytest

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
JS_TESTS = os.path.join(REPO_ROOT, "tests", "js")


def _node_major(node):
    try:
        version = subprocess.run([node, "--version"], capture_output=True, text=True, timeout=30).stdout
        return int(version.strip().lstrip("v").split(".")[0])
    except (OSError, ValueError, subprocess.SubprocessError):
        return 0


def test_javascript_unit_tests_pass():
    node = shutil.which("node")
    if node is None:
        pytest.skip("node is not installed here; run `make test-js` on the host")
    if _node_major(node) < 20:
        pytest.skip("the tests/js files need node 20 or newer")
    files = sorted(name for name in os.listdir(JS_TESTS) if name.endswith(".test.js"))
    assert files, "no tests/js/*.test.js files found"
    if not os.path.isdir(os.path.join(REPO_ROOT, "node_modules", "jsdom")):
        # In CI a missing install is a broken pipeline, not a reason to quietly test less.
        assert not os.environ.get("CI"), "jsdom is not installed: the workflow must run `npm ci` before pytest"
        files = [name for name in files if not name.endswith(".dom.test.js")]
    result = subprocess.run([node, "--test", *(os.path.join(JS_TESTS, name) for name in files)],
                            capture_output=True, text=True, timeout=180, cwd=REPO_ROOT)
    assert result.returncode == 0, result.stdout + result.stderr
