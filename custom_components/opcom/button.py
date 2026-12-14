"""Button platform: fetch / recalculate / gross-money day navigation."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import date, timedelta

from homeassistant.components.button import ButtonEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.util import dt as dt_util

from .const import DOMAIN, MANUFACTURER
from .money import local_day_key
from .runtime import OpcomConfigEntry, OpcomRuntime


@dataclass(frozen=True)
class OpcomButtonDef:
    key: str
    name: str
    icon: str
    press: Callable[[OpcomRuntime], Awaitable[None]]


async def _fetch_now(rt: OpcomRuntime) -> None:
    await rt.prices.async_force_fetch()


async def _recalculate(rt: OpcomRuntime) -> None:
    await rt.controller.async_recalculate(manual=True)


async def _today(rt: OpcomRuntime) -> None:
    # Same "today" as the ledger: market-time day.
    today = date.fromisoformat(local_day_key(dt_util.utcnow().timestamp()))
    await rt.ledger.async_set_selected_day(today)


async def _previous_day(rt: OpcomRuntime) -> None:
    await rt.ledger.async_set_selected_day(rt.ledger.selected_day - timedelta(days=1))


async def _next_day(rt: OpcomRuntime) -> None:
    await rt.ledger.async_set_selected_day(rt.ledger.selected_day + timedelta(days=1))


BUTTONS: tuple[OpcomButtonDef, ...] = (
    OpcomButtonDef("fetch_now", "OPCOM Fetch Now", "mdi:cloud-download", _fetch_now),
    OpcomButtonDef("recalculate_now", "OPCOM Recalculate Now", "mdi:calculator", _recalculate),
    OpcomButtonDef("gross_money_today", "OPCOM Gross Money Today", "mdi:calendar-today", _today),
    OpcomButtonDef(
        "gross_money_previous_day",
        "OPCOM Gross Money Previous Day",
        "mdi:chevron-left",
        _previous_day,
    ),
    OpcomButtonDef(
        "gross_money_next_day", "OPCOM Gross Money Next Day", "mdi:chevron-right", _next_day
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: OpcomConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    async_add_entities(OpcomButton(entry, d) for d in BUTTONS)


class OpcomButton(ButtonEntity):
    _attr_has_entity_name = False
    _attr_should_poll = False

    def __init__(self, entry: OpcomConfigEntry, defn: OpcomButtonDef) -> None:
        self._runtime = entry.runtime_data
        self._defn = defn
        self._attr_name = defn.name
        self._attr_icon = defn.icon
        self._attr_unique_id = f"{entry.entry_id}_{defn.key}"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, entry.entry_id)}, name="OPCOM", manufacturer=MANUFACTURER
        )

    async def async_press(self) -> None:
        await self._defn.press(self._runtime)
