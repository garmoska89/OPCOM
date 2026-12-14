"""Every entity id the sidebar panel binds to must really exist in HA."""

from __future__ import annotations

import re
from pathlib import Path

from homeassistant.core import HomeAssistant
from pytest_homeassistant_custom_component.test_util.aiohttp import AiohttpClientMocker

from tests.test_e2e import _setup

FRONTEND = Path(__file__).resolve().parents[1] / "custom_components" / "opcom" / "frontend"
ENTITY_RE = re.compile(
    r"['\"]((?:sensor|binary_sensor|switch|number|time|date|button)\.opcom_[a-z0-9_]+)['\"]"
)


def _panel_entity_ids() -> set[str]:
    ids: set[str] = set()
    for name in ("opcom-panel.js", "opcom-lib.js"):
        ids |= set(ENTITY_RE.findall((FRONTEND / name).read_text(encoding="utf-8")))
    return ids


async def test_panel_entities_exist(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    entry = await _setup(hass, aioclient_mock)
    ids = _panel_entity_ids()
    assert len(ids) > 40, "expected the panel to reference many OPCOM entities"
    missing = sorted(i for i in ids if hass.states.get(i) is None)
    assert not missing, f"panel references entities that do not exist: {missing}"
    assert await hass.config_entries.async_unload(entry.entry_id)
