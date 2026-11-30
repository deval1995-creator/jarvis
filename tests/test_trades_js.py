"""Runs the JavaScript tests for the TradingView watcher (tests/js/*.test.mjs) under Node."""

import shutil
import subprocess
from pathlib import Path

import pytest

JS = sorted((Path(__file__).parent / "js").glob("*.test.mjs"))


@pytest.mark.skipif(not shutil.which("node"), reason="needs Node")
@pytest.mark.parametrize("script", JS, ids=[p.name for p in JS])
def test_js(script):
    r = subprocess.run(["node", str(script)], capture_output=True, text=True, encoding="utf-8", timeout=60)
    assert r.returncode == 0, r.stdout + r.stderr
