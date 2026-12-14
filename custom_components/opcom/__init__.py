"""OPCOM - Romanian electricity market prices and battery scheduling."""

from __future__ import annotations

import logging
from datetime import date
from typing import Any

import voluptuous as vol

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import (
    HomeAssistant,
    ServiceCall,
    ServiceResponse,
    SupportsResponse,
)
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.typing import ConfigType
from homeassistant.util import dt as dt_util

from .const import DOMAIN, PLATFORMS

_LOGGER = logging.getLogger(__name__)

SERVICE_RECALCULATE = "recalculate"
SERVICE_FETCH_NOW = "fetch_now"
SERVICE_GET_DAY_REPORT = "get_day_report"
SERVICE_BACKFILL = "backfill"

ATTR_DATE = "date"
ATTR_DAYS = "days"

__all__ = ["get_conf", "async_setup", "async_setup_entry", "async_unload_entry"]


def get_conf(entry: ConfigEntry, key: str, default: Any = None) -> Any:
    """Read a config value: ``entry.options`` overrides ``entry.data``."""
    if key in entry.options:
        return entry.options[key]
    return entry.data.get(key, default)


def _runtime(hass: HomeAssistant):
    """runtime_data of the (single) loaded OPCOM entry."""
    for entry in hass.config_entries.async_loaded_entries(DOMAIN):
        runtime = getattr(entry, "runtime_data", None)
        if runtime is not None:
            return runtime
    raise ServiceValidationError("OPCOM is not set up")


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Register domain-level services (once)."""

    async def _recalculate(call: ServiceCall) -> None:
        await _runtime(hass).controller.async_recalculate(manual=True)

    async def _fetch_now(call: ServiceCall) -> None:
        await _runtime(hass).prices.async_force_fetch()

    async def _get_day_report(call: ServiceCall) -> ServiceResponse:
        day: date = call.data.get(ATTR_DATE) or dt_util.now().date()
        return _runtime(hass).ledger.day_report(day)

    async def _backfill(call: ServiceCall) -> None:
        await _runtime(hass).ledger.async_backfill(call.data[ATTR_DAYS])

    hass.services.async_register(DOMAIN, SERVICE_RECALCULATE, _recalculate)
    hass.services.async_register(DOMAIN, SERVICE_FETCH_NOW, _fetch_now)
    hass.services.async_register(
        DOMAIN,
        SERVICE_GET_DAY_REPORT,
        _get_day_report,
        schema=vol.Schema({vol.Optional(ATTR_DATE): cv.date}),
        supports_response=SupportsResponse.ONLY,
    )
    hass.services.async_register(
        DOMAIN,
        SERVICE_BACKFILL,
        _backfill,
        schema=vol.Schema(
            {vol.Required(ATTR_DAYS): vol.All(vol.Coerce(int), vol.Range(min=1, max=10))}
        ),
    )
    return True


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Set up OPCOM from a config entry."""
    # Imported lazily so the package always imports even if a sibling is missing.
    from .controller import OpcomController
    from .coordinator import OpcomPriceCoordinator
    from .ledger import OpcomLedger
    from .runtime import OpcomRuntime
    from .settings import OpcomSettings

    settings = OpcomSettings(hass, entry.entry_id)
    await settings.async_load()

    prices = OpcomPriceCoordinator(hass, entry, settings)
    await prices.async_load()
    await prices.async_config_entry_first_refresh()

    controller = OpcomController(hass, entry, settings, prices)
    ledger = OpcomLedger(hass, entry, settings, prices)
    await ledger.async_load()

    entry.runtime_data = OpcomRuntime(
        settings=settings, prices=prices, controller=controller, ledger=ledger
    )

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    await controller.async_start()
    await ledger.async_start()

    from .panel import async_register_panel  # sidebar panel (never raises)

    await async_register_panel(hass)

    entry.async_on_unload(entry.add_update_listener(_reload))
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Unload OPCOM."""
    from .panel import async_unregister_panel

    await async_unregister_panel(hass)
    runtime = entry.runtime_data
    await runtime.controller.async_stop()
    await runtime.ledger.async_stop()
    await runtime.prices.async_shutdown()
    await runtime.settings.async_flush()
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)


async def _reload(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Options/data changed: reload the entry."""
    await hass.config_entries.async_reload(entry.entry_id)
