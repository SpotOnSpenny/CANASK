"""The node:test files under tests/js (client-side logic the Python suite can't see), run from
pytest so they are part of the one suite wherever node is installed. CI's runner has it; the
Docker test image does not, so there this skips and `make test-js` runs them on the host."""
import os
import shutil
import subprocess

import pytest

JS_TESTS = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "js")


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
    files = sorted(os.path.join(JS_TESTS, name) for name in os.listdir(JS_TESTS)
                   if name.endswith(".test.js"))
    assert files, "no tests/js/*.test.js files found"
    result = subprocess.run([node, "--test", *files], capture_output=True, text=True, timeout=120)
    assert result.returncode == 0, result.stdout + result.stderr
