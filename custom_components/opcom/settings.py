"""User-adjustable settings (replaces the legacy input_number/input_boolean helpers).

One table (``SETTINGS``) drives the generic number / switch / time entities.
Values persist in a ``Store`` so they survive restarts, and listeners are
notified on change so coordinators can react (e.g. recompute, push cut-offs).
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import time
from typing import Any

from homeassistant.core import HomeAssistant
from homeassistant.helpers.storage import Store

from .const import STORAGE_KEY_SETTINGS, STORAGE_VERSION

KIND_NUMBER = "number"
KIND_SWITCH = "switch"
KIND_TIME = "time"


@dataclass(frozen=True)
class SettingDef:
    key: str
    kind: str  # KIND_*
    default: Any
    name: str
    icon: str | None = None
    unit: str | None = None
    min: float | None = None
    max: float | None = None
    step: float | None = None
    box: bool = False  # number mode: True = box, False = slider
    config: bool = False  # entity_category = config (hidden from default dashboards)


# Order = display order. Keys are the legacy helper ids without the "opcom_" prefix,
# so unique_id = f"{entry_id}_{key}" and the default entity_id is
# number.opcom_<key> / switch.opcom_<key> / time.opcom_<key>.
SETTINGS: tuple[SettingDef, ...] = (
    # ---- battery ----
    SettingDef("battery_capacity_ah", KIND_NUMBER, 1000.0, "Battery Capacity",
               "mdi:battery-high", "Ah", 5, 2000, 5),
    # ---- discharge ----
    SettingDef("battery_min_soc", KIND_NUMBER, 20.0, "Min SoC (stop discharge)",
               "mdi:battery-low", "%", 5, 80, 1),
    SettingDef("battery_max_discharge_a", KIND_NUMBER, 200.0, "Max Discharge Current",
               "mdi:current-dc", "A", 1, 500, 1),
    SettingDef("min_price_threshold", KIND_NUMBER, 0.0, "Min Price to Discharge",
               "mdi:cash", "lei/MWh", 0, 5000, 10, box=True),
    SettingDef("discharge_extra_taxes", KIND_NUMBER, 0.0, "Discharge Extra Taxes",
               "mdi:cash-plus", "RON/kWh", 0, 10, 0.01, box=True),
    SettingDef("discharge_tva", KIND_NUMBER, 0.0, "Discharge TVA",
               "mdi:percent", "%", 0, 100, 0.1, box=True),
    # ---- charge ----
    SettingDef("charge_target_soc", KIND_NUMBER, 80.0, "Charge Target SoC",
               "mdi:battery-charging-high", "%", 10, 100, 1),
    SettingDef("max_charge_current_a", KIND_NUMBER, 100.0, "Max Charge Current",
               "mdi:current-ac", "A", 1, 500, 1),
    SettingDef("max_charge_price", KIND_NUMBER, 500.0, "Max Price to Charge",
               "mdi:cash-minus", "lei/MWh", 0, 5000, 10, box=True),
    SettingDef("charge_extra_taxes", KIND_NUMBER, 0.0, "Charge Extra Taxes",
               "mdi:cash-plus", "RON/kWh", 0, 10, 0.01, box=True),
    SettingDef("charge_tva", KIND_NUMBER, 0.0, "Charge TVA",
               "mdi:percent", "%", 0, 100, 0.1, box=True),
    # ---- common ----
    SettingDef("recalc_interval_min", KIND_NUMBER, 30.0, "Recalculation Interval",
               "mdi:timer-refresh", "min", 5, 120, 5, config=True),
    SettingDef("fetch_interval_min", KIND_NUMBER, 30.0, "Fetch Interval",
               "mdi:cloud-download-outline", "min", 5, 120, 5, config=True),
    SettingDef("chart_day_offset", KIND_NUMBER, 0.0, "Chart Day Offset",
               "mdi:calendar-arrow-left", None, -10, 0, 1, box=True, config=True),
    SettingDef("cycle_start_time", KIND_TIME, time(14, 0), "Cycle Start Time",
               "mdi:calendar-clock", config=True),
    # ---- switches ----
    SettingDef("auto_discharge", KIND_SWITCH, False, "Auto Discharge",
               "mdi:battery-charging-outline"),
    SettingDef("auto_charge", KIND_SWITCH, False, "Auto Charge",
               "mdi:battery-charging"),
    SettingDef("notifications", KIND_SWITCH, False, "Notifications",
               "mdi:bell", config=True),
)

SETTING_BY_KEY: dict[str, SettingDef] = {s.key: s for s in SETTINGS}

TAX_KEYS = (
    "charge_extra_taxes", "charge_tva", "discharge_extra_taxes", "discharge_tva",
)


def _encode(defn: SettingDef, value: Any) -> Any:
    if defn.kind == KIND_TIME:
        return value.strftime("%H:%M:%S") if isinstance(value, time) else str(value)
    return value


def _decode(defn: SettingDef, raw: Any) -> Any:
    if defn.kind == KIND_TIME:
        try:
            return time.fromisoformat(str(raw))
        except ValueError:
            return defn.default
    if defn.kind == KIND_SWITCH:
        return bool(raw)
    try:
        return float(raw)
    except (TypeError, ValueError):
        return defn.default


class OpcomSettings:
    """Holds every user setting, persists it, and notifies listeners."""

    def __init__(self, hass: HomeAssistant, entry_id: str) -> None:
        self._hass = hass
        self._store: Store = Store(hass, STORAGE_VERSION, f"{STORAGE_KEY_SETTINGS}.{entry_id}")
        self._values: dict[str, Any] = {s.key: s.default for s in SETTINGS}
        self._listeners: list[Callable[[str, Any, Any], None]] = []

    async def async_load(self) -> None:
        data = await self._store.async_load() or {}
        for defn in SETTINGS:
            if defn.key in data:
                self._values[defn.key] = _decode(defn, data[defn.key])

    def get(self, key: str) -> Any:
        return self._values[key]

    def __getitem__(self, key: str) -> Any:
        return self._values[key]

    def as_dict(self) -> dict[str, Any]:
        return dict(self._values)

    def async_add_listener(
        self, callback: Callable[[str, Any, Any], None]
    ) -> Callable[[], None]:
        """Listen for changes: callback(key, old_value, new_value). Returns unsubscribe."""
        self._listeners.append(callback)

        def _remove() -> None:
            if callback in self._listeners:
                self._listeners.remove(callback)

        return _remove

    async def async_set(self, key: str, value: Any) -> None:
        """Validate/clamp, store, persist, notify. Unknown keys raise KeyError."""
        defn = SETTING_BY_KEY[key]
        if defn.kind == KIND_NUMBER:
            value = float(value)
            if defn.min is not None:
                value = max(defn.min, value)
            if defn.max is not None:
                value = min(defn.max, value)
        elif defn.kind == KIND_SWITCH:
            value = bool(value)
        old = self._values[key]
        if old == value:
            return
        self._values[key] = value
        self._store.async_delay_save(
            lambda: {k: _encode(SETTING_BY_KEY[k], v) for k, v in self._values.items()},
            1.0,
        )
        for cb in list(self._listeners):
            cb(key, old, value)

    async def async_flush(self) -> None:
        await self._store.async_save(
            {k: _encode(SETTING_BY_KEY[k], v) for k, v in self._values.items()}
        )
