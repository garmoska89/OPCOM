"""Sidebar panel registration + static file serving."""

from __future__ import annotations

from homeassistant.core import HomeAssistant
from pytest_homeassistant_custom_component.test_util.aiohttp import AiohttpClientMocker

from custom_components.opcom.panel import (
    PANEL_URL_PATH,
    async_register_panel,
    async_unregister_panel,
)

from tests.test_e2e import _setup  # same harness as the e2e tests


def _panels(hass: HomeAssistant) -> dict:
    return hass.data.get("frontend_panels", {})


async def test_panel_registered_served_and_removed(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, hass_client
) -> None:
    entry = await _setup(hass, aioclient_mock)

    panel = _panels(hass).get(PANEL_URL_PATH)
    assert panel is not None
    assert panel.sidebar_title == "OPCOM"
    assert panel.sidebar_icon == "mdi:battery-charging-medium"
    assert panel.require_admin is False
    custom = panel.config["_panel_custom"]
    assert custom["name"] == "opcom-panel"
    assert custom["module_url"].startswith("/opcom_static/opcom-panel.js?v=")
    assert custom["embed_iframe"] is False

    client = await hass_client()
    resp = await client.get("/opcom_static/opcom-panel.js")
    assert resp.status == 200
    body = await resp.text()
    assert "customElements.define('opcom-panel'" in body
    resp = await client.get("/opcom_static/opcom-lib.js")  # imported relatively
    assert resp.status == 200

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
    assert PANEL_URL_PATH not in _panels(hass)


async def test_register_twice_and_unregister_missing_never_raise(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    entry = await _setup(hass, aioclient_mock)
    await async_register_panel(hass)  # already registered -> no-op
    await async_register_panel(hass)
    assert PANEL_URL_PATH in _panels(hass)

    await async_unregister_panel(hass)
    await async_unregister_panel(hass)  # already gone -> no-op
    assert PANEL_URL_PATH not in _panels(hass)

    await async_register_panel(hass)  # can be registered again (static path kept)
    assert PANEL_URL_PATH in _panels(hass)

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
    assert PANEL_URL_PATH not in _panels(hass)


async def test_reload_reregisters_panel(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, hass_client
) -> None:
    entry = await _setup(hass, aioclient_mock)
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert PANEL_URL_PATH in _panels(hass)
    client = await hass_client()
    assert (await client.get("/opcom_static/opcom-panel.js")).status == 200
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
