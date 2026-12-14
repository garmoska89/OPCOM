"""Run the frontend JS tests (tests_js/) through the pip-installed Node 24.

Skipped when ``nodejs_wheel`` is not installed. Node comes from the wheel, so
no system Node / npm is needed; the JS tests are dependency-free (own DOM stub).
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

pytest.importorskip("nodejs_wheel")

ROOT = Path(__file__).resolve().parents[1]
FRONTEND = ROOT / "custom_components" / "opcom" / "frontend"
TESTS_JS = ROOT / "tests_js"
TEST_FILES = sorted(TESTS_JS.glob("*.test.mjs"))


def _node(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "nodejs_wheel", *args],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=180,
    )


@pytest.mark.parametrize("name", ["opcom-panel.js", "opcom-lib.js"])
def test_js_syntax(name: str) -> None:
    result = _node("--check", str(FRONTEND / name))
    assert result.returncode == 0, result.stderr


def test_js_files_exist() -> None:
    assert TEST_FILES, "no tests_js/*.test.mjs found"


def test_js_behaviour_suite() -> None:
    result = _node("--test", *[str(f) for f in TEST_FILES])
    assert result.returncode == 0, result.stdout[-6000:] + result.stderr[-2000:]
