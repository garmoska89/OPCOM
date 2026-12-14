"""Test configuration.

Windows: POSIX-only ``fcntl``/``resource`` are stubbed by the early plugin
``winstub.py`` (see pytest.ini). Nothing is stubbed on Linux/macOS.
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import pytest  # noqa: E402


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations):
    """Allow loading custom_components/opcom in HA tests."""
    yield
