"""OPCOM sensor platform: prices, schedule, live money and gross-money reports.

One small description dataclass + a value function per entity (no per-entity
classes). Three data sources:

* ``prices`` / ``controller`` -> ``CoordinatorEntity`` (updates pushed by the coordinator)
* ``push``                    -> entities that subscribe to ledger / settings callbacks
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from typing import Any

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity import EntityCategory
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity
from homeassistant.util import dt as dt_util

from . import prices as prices_mod
from .const import CONF_CURRENCY, DOMAIN, MANUFACTURER
from .runtime import OpcomConfigEntry, OpcomRuntime

PRICE_UNIT = "lei/MWh"
PRICE_UNIT_KWH = "lei/kWh"
MONEY_UNIT_LIVE = "lei"  # legacy live-today sensors use "lei"
ENERGY_UNIT = "kWh"

SOURCE_PRICES = "prices"
SOURCE_CONTROLLER = "controller"
SOURCE_PUSH = "push"

# Big list attributes: keep them out of the recorder database. HA reads this
# set per CLASS (not per instance), so it is the union over all sensors; names
# are unique to the sensors that carry them.
UNRECORDED_ATTRIBUTES = frozenset(
    {
        "today_prices", "tomorrow_prices", "apex_today", "apex_tomorrow",  # opcom_prices
        "discharge", "charge",  # opcom_schedule
        "discharge_windows", "charge_windows",  # opcom_window_queue
        "discharge_next_window", "charge_next_window",
    }
)


def device_info(entry: OpcomConfigEntry) -> DeviceInfo:
    return DeviceInfo(
        identifiers={(DOMAIN, entry.entry_id)}, name="OPCOM", manufacturer=MANUFACTURER
    )


@dataclass(frozen=True, kw_only=True)
class OpcomSensorDescription(SensorEntityDescription):
    """Entity description + how to read the value."""

    source: str
    value_fn: Callable[[OpcomRuntime], Any]
    attrs_fn: Callable[[OpcomRuntime], dict[str, Any]] | None = None
    # unit is the configured currency instead of ``native_unit_of_measurement``
    currency_unit: bool = False
    last_reset_fn: Callable[[OpcomRuntime], datetime | None] | None = None
    # push entities: (runtime, callback) -> list of unsubscribe callables
    subscribe_fn: Callable[[OpcomRuntime, Callable[[], None]], list[Callable[[], None]]] | None = None


# --------------------------------------------------------------------------- helpers
def _iso_day(day: date | None) -> str | None:
    return day.isoformat() if day else None


def _ts_iso(ts: float | None) -> str | None:
    if ts is None:
        return None
    return datetime.fromtimestamp(ts, tz=timezone.utc).isoformat()


def _round(value: float | None, digits: int) -> float | None:
    return None if value is None else round(value, digits)


def _day(rt: OpcomRuntime, which: str):
    data = rt.prices.data
    return getattr(data, which, None) if data is not None else None


def _prices(rt: OpcomRuntime, which: str) -> list[float]:
    day = _day(rt, which)
    return [float(p) for p in day.prices] if day is not None and day.prices else []


def _stat(rt: OpcomRuntime, which: str, stat: str) -> float | None:
    if rt.prices.data is None:
        return None
    return prices_mod.day_stats(_day(rt, which)).get(stat)


def _prices_attrs(rt: OpcomRuntime) -> dict[str, Any]:
    local_today = dt_util.now().date()
    return {
        "today_prices": _prices(rt, "today"),
        "tomorrow_prices": _prices(rt, "tomorrow"),
        "today_date": local_today.isoformat(),
        "tomorrow_date": (local_today + timedelta(days=1)).isoformat(),
        "apex_today": prices_mod.to_apex_series(_day(rt, "today")),
        "apex_tomorrow": prices_mod.to_apex_series(_day(rt, "tomorrow")),
    }


def _fetch_attrs(rt: OpcomRuntime) -> dict[str, Any]:
    d = rt.prices.data
    if d is None:
        return {}
    return {
        "last_success": _ts_iso(d.last_success_ts),
        "last_fetch": _ts_iso(d.last_fetch_ts),
        "feed_date": _iso_day(d.feed_date),
        "fetching": d.fetching,
    }


def _current_price(rt: OpcomRuntime) -> float | None:
    if rt.prices.data is None:
        return None
    return _round(rt.prices.current_price, 2)


def _current_price_kwh(rt: OpcomRuntime) -> float | None:
    if rt.prices.data is None:
        return None
    return _round(rt.prices.current_price_kwh, 4)


# schedule
def _sched(rt: OpcomRuntime) -> dict[str, Any]:
    return rt.controller.data or {}


def _schedule_attrs(rt: OpcomRuntime) -> dict[str, Any]:
    d = _sched(rt)
    return {
        "timestamp": d.get("timestamp"),
        "cycle": d.get("cycle"),
        "current_soc": d.get("current_soc"),
        "battery_voltage": d.get("battery_voltage"),
        "discharge": d.get("discharge"),
        "charge": d.get("charge"),
    }


def _periods(rt: OpcomRuntime, side: str) -> list[dict]:
    return list((_sched(rt).get(side) or {}).get("periods") or [])


def _queue_count(rt: OpcomRuntime, side: str) -> int:
    block = _sched(rt).get(side) or {}
    return int(block.get("windows_count", len(block.get("periods") or [])))


def _queue_state(rt: OpcomRuntime) -> str:
    return f"D:{_queue_count(rt, 'discharge')} C:{_queue_count(rt, 'charge')}"


def _queue_attrs(rt: OpcomRuntime) -> dict[str, Any]:
    dis, chg = _periods(rt, "discharge"), _periods(rt, "charge")
    return {
        "discharge_windows": dis,
        "charge_windows": chg,
        "discharge_next_window": dis[0] if dis else {},
        "charge_next_window": chg[0] if chg else {},
    }


def _slot_value(side: str) -> Callable[[OpcomRuntime], int]:
    def _fn(rt: OpcomRuntime) -> int:
        active = rt.controller.is_discharging if side == "discharge" else rt.controller.is_charging
        return 1 if active else 0

    return _fn


def _slot_attrs(side: str) -> Callable[[OpcomRuntime], dict[str, Any]]:
    def _fn(rt: OpcomRuntime) -> dict[str, Any]:
        return {"price_active": rt.controller.price_active(side)}

    return _fn


def _chart_label(rt: OpcomRuntime) -> str:
    offset = int(rt.settings.get("chart_day_offset") or 0)
    if offset == 0:
        return "Today"
    if offset == -1:
        return "Yesterday"
    return (dt_util.now() + timedelta(days=offset)).strftime("%a %d %b")


def _subscribe_chart_label(rt: OpcomRuntime, cb: Callable[[], None]):
    def _on_setting(key: str, _old: Any, _new: Any) -> None:
        if key == "chart_day_offset":
            cb()

    # the prices coordinator pushes every 15 min -> keeps weekday labels fresh at midnight
    return [rt.settings.async_add_listener(_on_setting), rt.prices.async_add_listener(cb)]


# money
def _ledger_subscribe(rt: OpcomRuntime, cb: Callable[[], None]):
    return [rt.ledger.async_add_listener(cb)]


def _live_energy(idx: int) -> Callable[[OpcomRuntime], float | None]:
    return lambda rt: rt.ledger.today_energy()[idx]


def _live_money(idx: int) -> Callable[[OpcomRuntime], float | None]:
    return lambda rt: _round(rt.ledger.today_live()[idx], 2)


def _day_report(rt: OpcomRuntime) -> dict[str, Any]:
    return rt.ledger.day_report(rt.ledger.selected_day)


def _month_key(rt: OpcomRuntime) -> str:
    return rt.ledger.selected_day.isoformat()[:7]


def _month_report(rt: OpcomRuntime) -> dict[str, Any]:
    return rt.ledger.month_report(_month_key(rt))


def _day_field(field: str):
    return lambda rt: _day_report(rt).get(field)


def _month_field(field: str):
    return lambda rt: _month_report(rt).get(field)


def _month_last_reset(rt: OpcomRuntime) -> datetime:
    day = rt.ledger.selected_day
    return dt_util.start_of_local_day(date(day.year, day.month, 1))


def _money(key: str, name: str, icon: str, value_fn, *, live: bool = False, **kw) -> OpcomSensorDescription:
    """Live (legacy "lei", state_class total) or gross-report (currency label) money."""
    if live:
        kw.update(native_unit_of_measurement=MONEY_UNIT_LIVE,
                  state_class=SensorStateClass.TOTAL, suggested_display_precision=2)
    else:
        kw.update(currency_unit=True)
        if kw.get("last_reset_fn"):  # monthly totals need total + last_reset
            kw["state_class"] = SensorStateClass.TOTAL
    return OpcomSensorDescription(
        key=key, name=name, icon=icon, source=SOURCE_PUSH, value_fn=value_fn,
        subscribe_fn=_ledger_subscribe, **kw,
    )


def _energy(key: str, name: str, value_fn, **kw) -> OpcomSensorDescription:
    return OpcomSensorDescription(
        key=key,
        name=name,
        source=SOURCE_PUSH,
        value_fn=value_fn,
        native_unit_of_measurement=ENERGY_UNIT,
        device_class=SensorDeviceClass.ENERGY,
        state_class=SensorStateClass.TOTAL,
        subscribe_fn=_ledger_subscribe,
        **kw,
    )


def _text(key: str, name: str, icon: str, value_fn, **kw) -> OpcomSensorDescription:
    return OpcomSensorDescription(
        key=key, name=name, icon=icon, source=SOURCE_PUSH, value_fn=value_fn,
        subscribe_fn=_ledger_subscribe, **kw,
    )


def _price_sensor(key: str, name: str, value_fn, **kw) -> OpcomSensorDescription:
    return OpcomSensorDescription(
        key=key, name=name, source=SOURCE_PRICES, value_fn=value_fn,
        native_unit_of_measurement=PRICE_UNIT, **kw,
    )


SENSORS: tuple[OpcomSensorDescription, ...] = (
    # ---- prices ----
    OpcomSensorDescription(
        key="opcom_prices", name="OPCOM Prices", source=SOURCE_PRICES,
        value_fn=lambda rt: _iso_day(getattr(_day(rt, "today"), "day", None)),
        attrs_fn=_prices_attrs,
    ),
    _price_sensor("opcom_current_price", "OPCOM Current Price", _current_price,
                  state_class=SensorStateClass.MEASUREMENT),
    _price_sensor("opcom_today_avg", "OPCOM Today Average",
                  lambda rt: _stat(rt, "today", "avg")),
    _price_sensor("opcom_today_min", "OPCOM Today Min", lambda rt: _stat(rt, "today", "min")),
    _price_sensor("opcom_today_max", "OPCOM Today Max", lambda rt: _stat(rt, "today", "max")),
    OpcomSensorDescription(
        key="opcom_current_price_kwh", name="OPCOM Current Price kWh", source=SOURCE_PRICES,
        value_fn=_current_price_kwh, native_unit_of_measurement=PRICE_UNIT_KWH,
        state_class=SensorStateClass.MEASUREMENT,
    ),
    _price_sensor("opcom_tomorrow_min", "OPCOM Tomorrow Min",
                  lambda rt: _stat(rt, "tomorrow", "min")),
    _price_sensor("opcom_tomorrow_max", "OPCOM Tomorrow Max",
                  lambda rt: _stat(rt, "tomorrow", "max")),
    OpcomSensorDescription(
        key="opcom_fetch_status", name="OPCOM Fetch Status", source=SOURCE_PRICES,
        value_fn=lambda rt: getattr(rt.prices.data, "last_status", None),
        attrs_fn=_fetch_attrs, entity_category=EntityCategory.DIAGNOSTIC,
        icon="mdi:cloud-download-outline",
    ),
    # ---- schedule ----
    OpcomSensorDescription(
        key="opcom_schedule", name="OPCOM Schedule", source=SOURCE_CONTROLLER,
        value_fn=lambda rt: _sched(rt).get("timestamp") or None,
        attrs_fn=_schedule_attrs,
    ),
    OpcomSensorDescription(
        key="opcom_discharged_slot", name="OPCOM Discharged Slot", source=SOURCE_CONTROLLER,
        value_fn=_slot_value("discharge"), attrs_fn=_slot_attrs("discharge"),
        icon="mdi:battery-arrow-down", state_class=SensorStateClass.MEASUREMENT,
    ),
    OpcomSensorDescription(
        key="opcom_charged_slot", name="OPCOM Charged Slot", source=SOURCE_CONTROLLER,
        value_fn=_slot_value("charge"), attrs_fn=_slot_attrs("charge"),
        icon="mdi:battery-arrow-up", state_class=SensorStateClass.MEASUREMENT,
    ),
    OpcomSensorDescription(
        key="opcom_window_queue", name="OPCOM Window Queue", source=SOURCE_CONTROLLER,
        value_fn=_queue_state, attrs_fn=_queue_attrs,
    ),
    OpcomSensorDescription(
        key="opcom_chart_day_label", name="OPCOM Chart Day Label", source=SOURCE_PUSH,
        value_fn=_chart_label, icon="mdi:calendar", subscribe_fn=_subscribe_chart_label,
    ),
    # ---- live money (today) ----
    _energy("opcom_battery_export_today", "OPCOM Battery Export Today", _live_energy(0)),
    _energy("opcom_battery_import_today", "OPCOM Battery Import Today", _live_energy(1)),
    _money("opcom_battery_revenue_today", "OPCOM Battery Revenue Today", "mdi:cash-plus",
           _live_money(0), live=True),
    _money("opcom_battery_cost_today", "OPCOM Battery Cost Today", "mdi:cash-minus",
           _live_money(1), live=True),
    _money("opcom_battery_profit_today", "OPCOM Battery Profit Today", "mdi:cash-check",
           _live_money(2), live=True),
    # ---- gross money: selected day ----
    _energy("opcom_gross_money_export_kwh", "OPCOM Gross Money Export kWh",
            _day_field("export_kwh")),
    _energy("opcom_gross_money_import_kwh", "OPCOM Gross Money Import kWh",
            _day_field("import_kwh")),
    _money("opcom_gross_money_revenue", "OPCOM Gross Money Revenue", "mdi:cash-plus",
           _day_field("revenue")),
    _money("opcom_gross_money_cost", "OPCOM Gross Money Cost", "mdi:cash-minus",
           _day_field("cost")),
    _money("opcom_gross_money_net", "OPCOM Gross Money Net", "mdi:cash-multiple",
           _day_field("net")),
    _text("opcom_gross_money_day_str", "OPCOM Gross Money Day", "mdi:calendar-check",
          _day_field("day")),
    _text("opcom_gross_money_slots_missing", "OPCOM Gross Money Slots Missing",
          "mdi:alert-circle-outline", _day_field("slots_missing")),
    # ---- gross money: selected month ----
    _text("opcom_gross_money_month_str", "OPCOM Gross Money Month", "mdi:calendar-month",
          _month_field("month"),
          attrs_fn=lambda rt: {"days_counted": _month_report(rt).get("month_days_counted")}),
    _energy("opcom_gross_money_month_export_kwh", "OPCOM Gross Money Month Export kWh",
            _month_field("month_export_kwh"), last_reset_fn=_month_last_reset),
    _energy("opcom_gross_money_month_import_kwh", "OPCOM Gross Money Month Import kWh",
            _month_field("month_import_kwh"), last_reset_fn=_month_last_reset),
    _money("opcom_gross_money_month_revenue", "OPCOM Gross Money Month Revenue",
           "mdi:cash-plus", _month_field("month_revenue"), last_reset_fn=_month_last_reset),
    _money("opcom_gross_money_month_cost", "OPCOM Gross Money Month Cost",
           "mdi:cash-minus", _month_field("month_cost"), last_reset_fn=_month_last_reset),
    _money("opcom_gross_money_month_net", "OPCOM Gross Money Month Net",
           "mdi:cash-multiple", _month_field("month_net"), last_reset_fn=_month_last_reset),
)


# --------------------------------------------------------------------------- entities
class _OpcomSensorMixin:
    """Shared behaviour of coordinator-backed and push-backed sensors."""

    entity_description: OpcomSensorDescription
    _attr_has_entity_name = False
    _unrecorded_attributes = UNRECORDED_ATTRIBUTES

    def _setup_common(
        self, entry: OpcomConfigEntry, description: OpcomSensorDescription
    ) -> None:
        self.entity_description = description
        self._runtime: OpcomRuntime = entry.runtime_data
        self._attr_name = description.name
        self._attr_unique_id = description.key
        self._attr_device_info = device_info(entry)
        self._attr_icon = description.icon
        if description.currency_unit:
            from . import get_conf  # lazy: avoid an import cycle with __init__

            self._attr_native_unit_of_measurement = get_conf(entry, CONF_CURRENCY, "RON")

    @property
    def native_value(self):
        try:
            return self.entity_description.value_fn(self._runtime)
        except (AttributeError, KeyError, TypeError, ValueError):
            return None

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        fn = self.entity_description.attrs_fn
        if fn is None:
            return None
        try:
            return fn(self._runtime)
        except (AttributeError, KeyError, TypeError, ValueError):
            return None

    @property
    def last_reset(self) -> datetime | None:
        fn = self.entity_description.last_reset_fn
        if fn is None:
            return None
        try:
            return fn(self._runtime)
        except (AttributeError, KeyError, TypeError, ValueError):
            return None


class OpcomCoordinatorSensor(_OpcomSensorMixin, CoordinatorEntity, SensorEntity):
    """Sensor driven by the price or controller coordinator."""

    def __init__(self, entry: OpcomConfigEntry, description: OpcomSensorDescription) -> None:
        runtime = entry.runtime_data
        coordinator = (
            runtime.prices if description.source == SOURCE_PRICES else runtime.controller
        )
        CoordinatorEntity.__init__(self, coordinator)
        self._setup_common(entry, description)


class OpcomPushSensor(_OpcomSensorMixin, SensorEntity):
    """Sensor refreshed by ledger / settings callbacks."""

    _attr_should_poll = False

    def __init__(self, entry: OpcomConfigEntry, description: OpcomSensorDescription) -> None:
        self._setup_common(entry, description)

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        sub = self.entity_description.subscribe_fn
        if sub is not None:
            for unsub in sub(self._runtime, self._handle_push):
                self.async_on_remove(unsub)

    @callback
    def _handle_push(self) -> None:
        if self.hass is not None and self.entity_id:
            self.async_write_ha_state()


async def async_setup_entry(
    hass: HomeAssistant,
    entry: OpcomConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Create every OPCOM sensor."""
    async_add_entities(
        (
            OpcomPushSensor(entry, d)
            if d.source == SOURCE_PUSH
            else OpcomCoordinatorSensor(entry, d)
        )
        for d in SENSORS
    )
