"""Tests for the number / switch / time / date / button platforms."""

from __future__ import annotations

import importlib
from collections.abc import Callable
from datetime import date, datetime, time, timedelta, timezone
from types import SimpleNamespace
from typing import Any

import pytest
from homeassistant.components.number import NumberMode
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from pytest_homeassistant_custom_component.common import MockConfigEntry

# importlib: `from custom_components.opcom import date` would return the
# `date` class that opcom/__init__.py imports from datetime, not the submodule.
button_platform = importlib.import_module("custom_components.opcom.button")
date_platform = importlib.import_module("custom_components.opcom.date")
number_platform = importlib.import_module("custom_components.opcom.number")
switch_platform = importlib.import_module("custom_components.opcom.switch")
time_platform = importlib.import_module("custom_components.opcom.time")
from custom_components.opcom.const import (
    CONF_BRAND,
    CONF_DEVICE,
    CONF_GRID_POWER_ENTITIES,
    DOMAIN,
    MANUFACTURER,
    OPCOM_URL,
)
from custom_components.opcom.runtime import OpcomRuntime
from custom_components.opcom.settings import (
    KIND_NUMBER,
    KIND_SWITCH,
    KIND_TIME,
    SETTING_BY_KEY,
    SETTINGS,
    TAX_KEYS,
    OpcomSettings,
)

UTC = timezone.utc
NOON = datetime(2026, 6, 10, 9, 0, tzinfo=UTC)  # 12:00 Bucharest
TODAY = date(2026, 6, 10)


# --------------------------------------------------------------------- fakes
class FakePrices:
    def __init__(self) -> None:
        self.fetches = 0

    async def async_force_fetch(self) -> None:
        self.fetches += 1


class FakeController:
    def __init__(self) -> None:
        self.calls: list[bool] = []

    async def async_recalculate(self, manual: bool = False) -> None:
        self.calls.append(manual)


class FakeLedger:
    def __init__(self, day: date = TODAY) -> None:
        self._day = day
        self.sets: list[date] = []
        self._listeners: list[Callable[[], None]] = []

    @property
    def selected_day(self) -> date:
        return self._day

    async def async_set_selected_day(self, day: date) -> None:
        self._day = day
        self.sets.append(day)
        for cb in list(self._listeners):
            cb()

    def async_add_listener(self, cb: Callable[[], None]) -> Callable[[], None]:
        self._listeners.append(cb)
        return lambda: self._listeners.remove(cb) if cb in self._listeners else None


@pytest.fixture(autouse=True)
def _frozen(freezer):
    freezer.move_to(NOON)
    return freezer


@pytest.fixture
def entry(hass: HomeAssistant) -> MockConfigEntry:
    entry = MockConfigEntry(domain=DOMAIN, data={}, entry_id="entry_1")
    entry.add_to_hass(hass)
    entry.runtime_data = OpcomRuntime(
        settings=OpcomSettings(hass, entry.entry_id),
        prices=FakePrices(),
        controller=FakeController(),
        ledger=FakeLedger(),
    )
    return entry


async def _setup(platform, hass: HomeAssistant, entry) -> list[Any]:
    added: list[Any] = []

    def _add(entities, *args, **kwargs) -> None:
        added.extend(entities)

    await platform.async_setup_entry(hass, entry, _add)
    return added


def _kind(kind: str):
    return [s for s in SETTINGS if s.kind == kind]


def _wire(hass: HomeAssistant, ent: Any, domain: str) -> None:
    """Minimal wiring so async_write_ha_state works on a detached entity."""
    ent.hass = hass
    ent.entity_id = f"{domain}.test_{ent._attr_unique_id}"


# -------------------------------------------------------------------- number
async def test_numbers_match_settings(hass: HomeAssistant, entry) -> None:
    ents = await _setup(number_platform, hass, entry)
    defs = _kind(KIND_NUMBER)
    assert len(ents) == len(defs)
    assert len({e.unique_id for e in ents}) == len(ents)
    for ent, d in zip(ents, defs, strict=True):
        assert ent.unique_id == f"entry_1_{d.key}"
        assert ent.name == f"OPCOM {d.name}"
        assert ent.has_entity_name is False
        assert ent.native_min_value == d.min
        assert ent.native_max_value == d.max
        assert ent.native_step == d.step
        assert ent.native_unit_of_measurement == d.unit
        assert ent.icon == d.icon
        assert ent.mode == (NumberMode.BOX if d.box else NumberMode.SLIDER)
        assert ent.entity_category == (EntityCategory.CONFIG if d.config else None)
        assert ent.device_info["identifiers"] == {(DOMAIN, "entry_1")}
        assert ent.device_info["name"] == "OPCOM"
        assert ent.device_info["manufacturer"] == MANUFACTURER
        assert isinstance(ent.native_value, float)
        assert ent.native_value == float(d.default)


async def test_number_set_persists_and_clamps(hass: HomeAssistant, entry) -> None:
    ents = {e.unique_id: e for e in await _setup(number_platform, hass, entry)}
    settings = entry.runtime_data.settings
    soc = ents["entry_1_battery_min_soc"]
    await soc.async_set_native_value(35)
    assert settings.get("battery_min_soc") == 35.0
    assert soc.native_value == 35.0
    await soc.async_set_native_value(1000)  # above max 80
    assert settings.get("battery_min_soc") == 80.0
    await soc.async_set_native_value(-5)  # below min 5
    assert settings.get("battery_min_soc") == 5.0
    assert soc.native_value == 5.0


async def test_tax_numbers_default_zero(hass: HomeAssistant, entry) -> None:
    ents = {e.unique_id: e for e in await _setup(number_platform, hass, entry)}
    for key in TAX_KEYS:
        assert ents[f"entry_1_{key}"].native_value == 0.0
        assert ents[f"entry_1_{key}"].mode == NumberMode.BOX
    assert ents["entry_1_discharge_extra_taxes"].native_unit_of_measurement == "RON/kWh"
    assert ents["entry_1_charge_tva"].native_unit_of_measurement == "%"


async def test_number_listener_only_own_key(hass: HomeAssistant, entry) -> None:
    ents = {e.unique_id: e for e in await _setup(number_platform, hass, entry)}
    soc = ents["entry_1_battery_min_soc"]
    cap = ents["entry_1_battery_capacity_ah"]
    for ent in (soc, cap):
        _wire(hass, ent, "number")
        await ent.async_added_to_hass()
    writes: list[str] = []
    for ent in (soc, cap):
        ent.async_write_ha_state = lambda e=ent: writes.append(e.unique_id)
    await entry.runtime_data.settings.async_set("battery_min_soc", 33)
    assert writes == ["entry_1_battery_min_soc"]
    writes.clear()
    await entry.runtime_data.settings.async_set("battery_capacity_ah", 500)
    assert writes == ["entry_1_battery_capacity_ah"]


async def test_number_unsubscribes_on_remove(hass: HomeAssistant, entry) -> None:
    ent = (await _setup(number_platform, hass, entry))[0]
    _wire(hass, ent, "number")
    await ent.async_added_to_hass()
    settings = entry.runtime_data.settings
    assert len(settings._listeners) == 1
    # entity lifecycle removal callbacks
    for cb in ent._on_remove or []:
        cb()
    assert settings._listeners == []


# -------------------------------------------------------------------- switch
async def test_switches_match_settings(hass: HomeAssistant, entry) -> None:
    ents = await _setup(switch_platform, hass, entry)
    defs = _kind(KIND_SWITCH)
    assert len(ents) == len(defs) == 3
    assert len({e.unique_id for e in ents}) == len(ents)
    for ent, d in zip(ents, defs, strict=True):
        assert ent.unique_id == f"entry_1_{d.key}"
        assert ent.name == f"OPCOM {d.name}"
        assert ent.has_entity_name is False
        assert ent.icon == d.icon
        assert ent.entity_category == (EntityCategory.CONFIG if d.config else None)
        assert ent.device_info["identifiers"] == {(DOMAIN, "entry_1")}
        assert ent.is_on is False


async def test_switch_on_off(hass: HomeAssistant, entry) -> None:
    ents = {e.unique_id: e for e in await _setup(switch_platform, hass, entry)}
    sw = ents["entry_1_auto_discharge"]
    settings = entry.runtime_data.settings
    await sw.async_turn_on()
    assert settings.get("auto_discharge") is True
    assert sw.is_on is True
    assert settings.get("auto_charge") is False
    await sw.async_turn_off()
    assert settings.get("auto_discharge") is False
    assert sw.is_on is False


async def test_switch_listener_only_own_key(hass: HomeAssistant, entry) -> None:
    ents = {e.unique_id: e for e in await _setup(switch_platform, hass, entry)}
    dis, chg = ents["entry_1_auto_discharge"], ents["entry_1_auto_charge"]
    writes: list[str] = []
    for ent in (dis, chg):
        _wire(hass, ent, "switch")
        await ent.async_added_to_hass()
        ent.async_write_ha_state = lambda e=ent: writes.append(e.unique_id)
    await chg.async_turn_on()
    assert writes == ["entry_1_auto_charge"]
    # external change (e.g. controller) also refreshes the entity
    writes.clear()
    await entry.runtime_data.settings.async_set("auto_discharge", True)
    assert writes == ["entry_1_auto_discharge"]


# ---------------------------------------------------------------------- time
async def test_time_entity(hass: HomeAssistant, entry) -> None:
    ents = await _setup(time_platform, hass, entry)
    defs = _kind(KIND_TIME)
    assert len(ents) == len(defs) == 1
    ent = ents[0]
    assert ent.unique_id == "entry_1_cycle_start_time"
    assert ent.name == "OPCOM Cycle Start Time"
    assert ent.has_entity_name is False
    assert ent.entity_category == EntityCategory.CONFIG
    assert ent.native_value == SETTING_BY_KEY["cycle_start_time"].default == time(14, 0)
    await ent.async_set_value(time(15, 30))
    assert entry.runtime_data.settings.get("cycle_start_time") == time(15, 30)
    assert ent.native_value == time(15, 30)


async def test_time_listener(hass: HomeAssistant, entry) -> None:
    ent = (await _setup(time_platform, hass, entry))[0]
    _wire(hass, ent, "time")
    await ent.async_added_to_hass()
    writes: list[str] = []
    ent.async_write_ha_state = lambda: writes.append("w")
    await entry.runtime_data.settings.async_set("battery_min_soc", 40)
    assert writes == []
    await entry.runtime_data.settings.async_set("cycle_start_time", time(13, 0))
    assert writes == ["w"]


# ---------------------------------------------------------------------- date
async def test_date_entity(hass: HomeAssistant, entry) -> None:
    ents = await _setup(date_platform, hass, entry)
    assert len(ents) == 1
    ent = ents[0]
    ledger = entry.runtime_data.ledger
    assert ent.unique_id == "entry_1_gross_money_day"
    assert ent.name == "OPCOM Gross Money Day"
    assert ent.has_entity_name is False
    assert ent.device_info["identifiers"] == {(DOMAIN, "entry_1")}
    assert ent.native_value == TODAY
    _wire(hass, ent, "date")
    await ent.async_added_to_hass()
    writes: list[str] = []
    ent.async_write_ha_state = lambda: writes.append("w")
    await ent.async_set_value(date(2026, 5, 1))
    assert ledger.sets == [date(2026, 5, 1)]
    assert ent.native_value == date(2026, 5, 1)
    assert writes == ["w"]  # ledger listener refreshed the state


# -------------------------------------------------------------------- button
async def test_buttons(hass: HomeAssistant, entry) -> None:
    ents = {e.unique_id: e for e in await _setup(button_platform, hass, entry)}
    assert set(ents) == {
        "entry_1_fetch_now",
        "entry_1_recalculate_now",
        "entry_1_gross_money_today",
        "entry_1_gross_money_previous_day",
        "entry_1_gross_money_next_day",
    }
    assert ents["entry_1_fetch_now"].name == "OPCOM Fetch Now"
    assert ents["entry_1_recalculate_now"].name == "OPCOM Recalculate Now"
    assert ents["entry_1_gross_money_today"].name == "OPCOM Gross Money Today"
    assert ents["entry_1_gross_money_previous_day"].name == "OPCOM Gross Money Previous Day"
    assert ents["entry_1_gross_money_next_day"].name == "OPCOM Gross Money Next Day"
    for e in ents.values():
        assert e.has_entity_name is False
        assert e.device_info["identifiers"] == {(DOMAIN, "entry_1")}
        assert e.entity_category is None

    rt = entry.runtime_data
    await ents["entry_1_fetch_now"].async_press()
    assert rt.prices.fetches == 1
    await ents["entry_1_recalculate_now"].async_press()
    assert rt.controller.calls == [True]


async def test_gross_money_navigation_buttons(hass: HomeAssistant, entry) -> None:
    ents = {e.unique_id: e for e in await _setup(button_platform, hass, entry)}
    ledger = entry.runtime_data.ledger
    await ents["entry_1_gross_money_previous_day"].async_press()
    assert ledger.selected_day == TODAY - timedelta(days=1)
    await ents["entry_1_gross_money_previous_day"].async_press()
    assert ledger.selected_day == TODAY - timedelta(days=2)
    await ents["entry_1_gross_money_next_day"].async_press()
    assert ledger.selected_day == TODAY - timedelta(days=1)
    # month boundary
    ledger._day = date(2026, 3, 1)
    await ents["entry_1_gross_money_previous_day"].async_press()
    assert ledger.selected_day == date(2026, 2, 28)
    await ents["entry_1_gross_money_today"].async_press()
    assert ledger.selected_day == TODAY  # frozen 12:00 Bucharest on 2026-06-10


# ----------------------------------------------------------------- end to end
def _feed_body(day: date, n: int = 96) -> str:
    items = "".join(
        f"<strong>Interval {i}</strong><br>Preț [lei/MWh]: {100 + i * 1.5}<br>"
        f"Volum tranzacționat [MWh]: {1354.6 + i}<br>"
        for i in range(1, n + 1)
    )
    desc = f"<strong>Data: {day}</strong><br>{items}"
    return (
        '<?xml version="1.0" encoding="utf-8"?><rss version="2.0"><channel>'
        f"<item><description><![CDATA[{desc}]]></description></item></channel></rss>"
    )


async def test_end_to_end_setup_service_unload(hass: HomeAssistant, aioclient_mock) -> None:
    aioclient_mock.get(OPCOM_URL, text=_feed_body(TODAY))
    device = "solis_test"
    hass.states.async_set(f"sensor.{device}_battery_soc", "50")
    hass.states.async_set(f"sensor.{device}_battery_voltage", "52")
    hass.states.async_set(f"sensor.{device}_grid_power_net", "0")
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={
            CONF_BRAND: "Solis",
            CONF_DEVICE: device,
            CONF_GRID_POWER_ENTITIES: [f"sensor.{device}_grid_power_net"],
        },
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    states = hass.states
    assert states.get("number.opcom_battery_min_soc") is not None
    assert states.get("switch.opcom_auto_discharge") is not None
    assert states.get("time.opcom_cycle_start_time") is not None
    assert states.get("date.opcom_gross_money_day") is not None
    assert states.get("button.opcom_fetch_now") is not None
    assert states.get("sensor.opcom_current_price") is not None
    assert float(states.get("number.opcom_battery_min_soc").state) == 20.0

    await hass.services.async_call(
        "number",
        "set_value",
        {"entity_id": "number.opcom_battery_min_soc", "value": 42},
        blocking=True,
    )
    await hass.async_block_till_done()
    assert float(states.get("number.opcom_battery_min_soc").state) == 42.0
    assert entry.runtime_data.settings.get("battery_min_soc") == 42.0

    await hass.services.async_call(
        "switch", "turn_on", {"entity_id": "switch.opcom_notifications"}, blocking=True
    )
    assert states.get("switch.opcom_notifications").state == "on"

    await hass.services.async_call(
        "button", "press", {"entity_id": "button.opcom_gross_money_previous_day"},
        blocking=True,
    )
    assert states.get("date.opcom_gross_money_day").state == "2026-06-09"

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
    assert states.get("number.opcom_battery_min_soc").state == "unavailable"
