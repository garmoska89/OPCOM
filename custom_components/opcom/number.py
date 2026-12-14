"""Number platform: every ``KIND_NUMBER`` setting."""

from __future__ import annotations

from typing import Any

from homeassistant.components.number import NumberEntity, NumberMode
from homeassistant.core import HomeAssistant, callback
from homeassistant.const import EntityCategory
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import DOMAIN, MANUFACTURER
from .runtime import OpcomConfigEntry
from .settings import KIND_NUMBER, SETTINGS, OpcomSettings, SettingDef


async def async_setup_entry(
    hass: HomeAssistant,
    entry: OpcomConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    settings = entry.runtime_data.settings
    async_add_entities(
        OpcomNumber(entry.entry_id, settings, defn)
        for defn in SETTINGS
        if defn.kind == KIND_NUMBER
    )


class OpcomNumber(NumberEntity):
    """A user-adjustable numeric setting."""

    _attr_has_entity_name = False
    _attr_should_poll = False

    def __init__(self, entry_id: str, settings: OpcomSettings, defn: SettingDef) -> None:
        self._settings = settings
        self._defn = defn
        self._attr_name = f"OPCOM {defn.name}"
        self._attr_unique_id = f"{entry_id}_{defn.key}"
        # Slug from the setting key (= legacy helper id), not from the display name.
        self.entity_id = f"number.opcom_{defn.key}"
        self._attr_icon = defn.icon
        self._attr_native_unit_of_measurement = defn.unit
        if defn.min is not None:
            self._attr_native_min_value = float(defn.min)
        if defn.max is not None:
            self._attr_native_max_value = float(defn.max)
        if defn.step is not None:
            self._attr_native_step = float(defn.step)
        self._attr_mode = NumberMode.BOX if defn.box else NumberMode.SLIDER
        if defn.config:
            self._attr_entity_category = EntityCategory.CONFIG
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, entry_id)}, name="OPCOM", manufacturer=MANUFACTURER
        )

    @property
    def native_value(self) -> float:
        return float(self._settings.get(self._defn.key))

    async def async_set_native_value(self, value: float) -> None:
        await self._settings.async_set(self._defn.key, value)

    async def async_added_to_hass(self) -> None:
        self.async_on_remove(self._settings.async_add_listener(self._on_setting))

    @callback
    def _on_setting(self, key: str, old: Any, new: Any) -> None:
        if key == self._defn.key:
            self.async_write_ha_state()
