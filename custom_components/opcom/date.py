"""Date platform: the day shown in the Gross Money sensors."""

from __future__ import annotations

from datetime import date

from homeassistant.components.date import DateEntity
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import DOMAIN, MANUFACTURER
from .runtime import OpcomConfigEntry


async def async_setup_entry(
    hass: HomeAssistant,
    entry: OpcomConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    async_add_entities([OpcomGrossMoneyDate(entry)])


class OpcomGrossMoneyDate(DateEntity):
    """Selected day of the gross-money report (backed by the ledger)."""

    _attr_has_entity_name = False
    _attr_should_poll = False
    _attr_name = "OPCOM Gross Money Day"
    _attr_icon = "mdi:calendar"

    def __init__(self, entry: OpcomConfigEntry) -> None:
        self._ledger = entry.runtime_data.ledger
        self._attr_unique_id = f"{entry.entry_id}_gross_money_day"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, entry.entry_id)}, name="OPCOM", manufacturer=MANUFACTURER
        )

    @property
    def native_value(self) -> date:
        return self._ledger.selected_day

    async def async_set_value(self, value: date) -> None:
        await self._ledger.async_set_selected_day(value)

    async def async_added_to_hass(self) -> None:
        self.async_on_remove(self._ledger.async_add_listener(self._on_ledger))

    @callback
    def _on_ledger(self) -> None:
        self.async_write_ha_state()
