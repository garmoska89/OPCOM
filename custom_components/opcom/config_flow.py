"""Config flow and options flow for OPCOM."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

import voluptuous as vol

from homeassistant.config_entries import (
    ConfigEntry,
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlow,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import selector

from . import get_conf
from .const import (
    BRAND_PREFIXES,
    BRAND_SOLIS,
    BRANDS,
    CONF_BRAND,
    CONF_CURRENCY,
    CONF_DEVICE,
    CONF_GRID_POWER_ENTITIES,
    CONF_INVERT_GRID_SIGN,
    DISCOVERY_SUFFIX,
    DOMAIN,
    INVERTER_ENTITIES,
    NAME,
)

DEFAULT_CURRENCY = "RON"
NO_DEVICES_HINT = (
    "No inverter devices were detected. You can type the device prefix manually "
    "(e.g. solis_s6_eh3p_master)."
)
_SIBLINGS = (("_master", "_slave"), ("_slave", "_master"))


def discover_devices(hass: HomeAssistant, brand: str) -> list[str]:
    """Unique device prefixes of ``sensor.<prefix>_battery_soc`` for the brand."""
    prefixes = BRAND_PREFIXES.get(brand, ())
    found: set[str] = set()
    for entity_id in hass.states.async_entity_ids("sensor"):
        object_id = entity_id.split(".", 1)[1]
        if not object_id.endswith(DISCOVERY_SUFFIX):
            continue
        device = object_id[: -len(DISCOVERY_SUFFIX)]
        if device and device.startswith(prefixes):
            found.add(device)
    return sorted(found)


def default_grid_entities(hass: HomeAssistant, device: str) -> list[str]:
    """Existing grid_power_net sensor of the device (+ master/slave sibling)."""
    template = INVERTER_ENTITIES["grid_power_net"]
    result: list[str] = []
    own = template.format(d=device)
    if hass.states.get(own) is not None:
        result.append(own)
    for suffix, other in _SIBLINGS:
        if device.endswith(suffix):
            sibling = template.format(d=device[: -len(suffix)] + other)
            if hass.states.get(sibling) is not None and sibling not in result:
                result.append(sibling)
            break
    return result


def _brand_schema(default: str) -> vol.Schema:
    return vol.Schema(
        {
            vol.Required(CONF_BRAND, default=default): selector.SelectSelector(
                selector.SelectSelectorConfig(
                    options=list(BRANDS),
                    mode=selector.SelectSelectorMode.DROPDOWN,
                )
            )
        }
    )


def _device_schema(devices: list[str], default: str | None) -> vol.Schema:
    key = (
        vol.Required(CONF_DEVICE, default=default)
        if default
        else vol.Required(CONF_DEVICE)
    )
    return vol.Schema(
        {
            key: selector.SelectSelector(
                selector.SelectSelectorConfig(
                    options=devices,
                    custom_value=True,
                    mode=selector.SelectSelectorMode.DROPDOWN,
                )
            )
        }
    )


def _grid_schema(entities: list[str], invert: bool, currency: str) -> vol.Schema:
    return vol.Schema(
        {
            vol.Required(
                CONF_GRID_POWER_ENTITIES, default=entities
            ): selector.EntitySelector(
                selector.EntitySelectorConfig(domain="sensor", multiple=True)
            ),
            vol.Required(
                CONF_INVERT_GRID_SIGN, default=invert
            ): selector.BooleanSelector(),
            vol.Required(CONF_CURRENCY, default=currency): selector.TextSelector(),
        }
    )


def _clean_grid_input(user_input: Mapping[str, Any]) -> dict[str, Any]:
    entities = list(dict.fromkeys(user_input.get(CONF_GRID_POWER_ENTITIES) or []))
    return {
        CONF_GRID_POWER_ENTITIES: entities,
        CONF_INVERT_GRID_SIGN: bool(user_input.get(CONF_INVERT_GRID_SIGN, False)),
        CONF_CURRENCY: (user_input.get(CONF_CURRENCY) or "").strip()
        or DEFAULT_CURRENCY,
    }


class OpcomConfigFlow(ConfigFlow, domain=DOMAIN):
    """Brand -> device -> grid sensors."""

    VERSION = 1

    def __init__(self) -> None:
        self._brand: str = BRAND_SOLIS
        self._device: str = ""
        self._reconfiguring = False

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> OpcomOptionsFlow:
        return OpcomOptionsFlow()

    # ---- initial setup -------------------------------------------------------
    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        if self._async_current_entries():
            return self.async_abort(reason="single_instance_allowed")
        await self.async_set_unique_id(DOMAIN)
        self._abort_if_unique_id_configured()
        self._reconfiguring = False
        if user_input is not None:
            self._brand = user_input[CONF_BRAND]
            return await self.async_step_device()
        return self.async_show_form(
            step_id="user", data_schema=_brand_schema(self._brand)
        )

    async def async_step_device(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            device = str(user_input[CONF_DEVICE]).strip()
            if device:
                self._device = device
                if self._reconfiguring:
                    return self._finish_reconfigure()
                return await self.async_step_grid()
            errors[CONF_DEVICE] = "device_required"

        devices = discover_devices(self.hass, self._brand)
        # 'no_devices' is a non-blocking hint: custom values stay allowed.
        placeholders = {"hint": "" if devices else NO_DEVICES_HINT}
        default = self._device or (devices[0] if len(devices) == 1 else None)
        return self.async_show_form(
            step_id="device",
            data_schema=_device_schema(devices, default),
            errors=errors,
            description_placeholders=placeholders,
        )

    async def async_step_grid(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            grid = _clean_grid_input(user_input)
            if grid[CONF_GRID_POWER_ENTITIES]:
                return self.async_create_entry(
                    title=NAME,
                    data={
                        CONF_BRAND: self._brand,
                        CONF_DEVICE: self._device,
                        **grid,
                    },
                )
            errors[CONF_GRID_POWER_ENTITIES] = "no_grid_entity"
            defaults = grid[CONF_GRID_POWER_ENTITIES]
            invert, currency = grid[CONF_INVERT_GRID_SIGN], grid[CONF_CURRENCY]
        else:
            defaults = default_grid_entities(self.hass, self._device)
            invert, currency = False, DEFAULT_CURRENCY
        return self.async_show_form(
            step_id="grid",
            data_schema=_grid_schema(defaults, invert, currency),
            errors=errors,
        )

    # ---- reconfigure (brand / device) ---------------------------------------
    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        entry = self._get_reconfigure_entry()
        self._reconfiguring = True
        if user_input is not None:
            self._brand = user_input[CONF_BRAND]
            self._device = ""
            return await self.async_step_device()
        self._brand = get_conf(entry, CONF_BRAND, BRAND_SOLIS)
        self._device = get_conf(entry, CONF_DEVICE, "")
        return self.async_show_form(
            step_id="reconfigure", data_schema=_brand_schema(self._brand)
        )

    def _finish_reconfigure(self) -> ConfigFlowResult:
        entry = self._get_reconfigure_entry()
        # options override data; drop stale overrides so the new values win.
        options = {
            k: v
            for k, v in entry.options.items()
            if k not in (CONF_BRAND, CONF_DEVICE)
        }
        # The update listener registered in async_setup_entry reloads the entry.
        return self.async_update_and_abort(
            entry,
            data_updates={CONF_BRAND: self._brand, CONF_DEVICE: self._device},
            options=options,
        )


class OpcomOptionsFlow(OptionsFlow):
    """Edit grid sensors, sign and currency. Saved to entry.options."""

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        entry = self.config_entry
        errors: dict[str, str] = {}
        if user_input is not None:
            grid = _clean_grid_input(user_input)
            if grid[CONF_GRID_POWER_ENTITIES]:
                return self.async_create_entry(data=grid)
            errors[CONF_GRID_POWER_ENTITIES] = "no_grid_entity"
            entities = grid[CONF_GRID_POWER_ENTITIES]
            invert, currency = grid[CONF_INVERT_GRID_SIGN], grid[CONF_CURRENCY]
        else:
            entities = list(get_conf(entry, CONF_GRID_POWER_ENTITIES, []) or [])
            invert = bool(get_conf(entry, CONF_INVERT_GRID_SIGN, False))
            currency = get_conf(entry, CONF_CURRENCY, DEFAULT_CURRENCY)
        return self.async_show_form(
            step_id="init",
            data_schema=_grid_schema(entities, invert, currency),
            errors=errors,
        )
