"""Sidebar panel: serves ``frontend/`` and registers the ``opcom-panel`` element.

Both functions are idempotent and never raise: registering twice or removing a
panel that is not there is a no-op.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path

from homeassistant.components import frontend, panel_custom
from homeassistant.components.http import StaticPathConfig
from homeassistant.core import HomeAssistant

from .const import DOMAIN

_LOGGER = logging.getLogger(__name__)

PANEL_URL_PATH = "opcom"
PANEL_ELEMENT = "opcom-panel"
STATIC_URL = "/opcom_static"
PANEL_JS = "opcom-panel.js"
FRONTEND_DIR = Path(__file__).parent / "frontend"

# hass.data keys
_DATA_STATIC = f"{DOMAIN}_static_registered"  # static path registered (once per hass)
_DATA_PANEL = f"{DOMAIN}_panel_registered"  # sidebar panel currently registered


def _version() -> str:
    """Integration version from manifest.json (cache-buster for the module URL)."""
    try:
        manifest = json.loads((Path(__file__).parent / "manifest.json").read_text("utf-8"))
        return str(manifest.get("version", "0"))
    except (OSError, ValueError):
        return "0"


async def async_register_panel(hass: HomeAssistant) -> None:
    """Serve the frontend directory (once) and add the sidebar entry."""
    if not hass.data.get(_DATA_STATIC):
        try:
            await hass.http.async_register_static_paths(
                [StaticPathConfig(STATIC_URL, str(FRONTEND_DIR), cache_headers=False)]
            )
            hass.data[_DATA_STATIC] = True
        except Exception:  # noqa: BLE001 - e.g. route already exists after a reload
            _LOGGER.debug("OPCOM static path already registered", exc_info=True)
            hass.data[_DATA_STATIC] = True

    if hass.data.get(_DATA_PANEL):
        return
    try:
        await panel_custom.async_register_panel(
            hass,
            webcomponent_name=PANEL_ELEMENT,
            frontend_url_path=PANEL_URL_PATH,
            module_url=f"{STATIC_URL}/{PANEL_JS}?v={_version()}",
            sidebar_title="OPCOM",
            sidebar_icon="mdi:battery-charging-medium",
            require_admin=False,
            config={},
        )
        hass.data[_DATA_PANEL] = True
    except Exception:  # noqa: BLE001 - panel already registered (ValueError) or similar
        _LOGGER.warning("Could not register the OPCOM panel", exc_info=True)


async def async_unregister_panel(hass: HomeAssistant) -> None:
    """Remove the sidebar entry (the static path stays: it cannot be unregistered)."""
    hass.data.pop(_DATA_PANEL, None)
    frontend.async_remove_panel(hass, PANEL_URL_PATH, warn_if_unknown=False)
