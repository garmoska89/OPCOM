"""Schedule controller: optimizer runner, inverter applier and safety guard.

Replaces the legacy ``opcom_battery_schedule.yaml`` (scripts + automations).
Behaviour reference: ``docs/legacy_schedule_spec.md``.

The controller is a ``DataUpdateCoordinator`` that is never polled
(``update_interval=None``); it drives itself from clock-aligned time triggers,
inverter state changes and settings changes, and pushes its schedule dict with
``async_set_updated_data``.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from datetime import datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import (
    EVENT_HOMEASSISTANT_STARTED,
    STATE_ON,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
)
from homeassistant.core import CALLBACK_TYPE, Event, HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.event import (
    async_call_later,
    async_track_state_change_event,
    async_track_time_change,
)
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator
from homeassistant.util import dt as dt_util

from . import optimizer
from .const import CONF_DEVICE, INVERTER_ENTITIES, MARKET_TZ
from .settings import OpcomSettings

_LOGGER = logging.getLogger(__name__)

SIDES = ("discharge", "charge")
_BAD = (STATE_UNKNOWN, STATE_UNAVAILABLE, "", None)

# per side: (auto flag, slot current setting, slot cut-off setting)
_SIDE_SETTINGS: dict[str, tuple[str, str, str]] = {
    "discharge": ("auto_discharge", "battery_max_discharge_a", "battery_min_soc"),
    "charge": ("auto_charge", "max_charge_current_a", "charge_target_soc"),
}

# Grace after controller creation (~HA start) during which the "inverter lost"
# logic never switches anything off.
STARTUP_GRACE = timedelta(minutes=10)
MISSING_TICKS_TO_GIVE_UP = 2

NOTIF_SCHEDULE = "opcom_schedule"
NOTIF_LOST = "opcom_inverter_lost"


def _pending_side() -> dict:
    return {"status": "pending", "message": "Not calculated yet", "periods": []}


def _to_float(value: Any) -> float | None:
    if value in _BAD:
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


class OpcomController(DataUpdateCoordinator[dict]):
    """Runs the optimizer and applies the next window to inverter slot 1."""

    def __init__(
        self,
        hass: HomeAssistant,
        entry: ConfigEntry,
        settings: OpcomSettings,
        prices: Any,
    ) -> None:
        super().__init__(
            hass,
            _LOGGER,
            name="OPCOM schedule",
            config_entry=entry,
            update_interval=None,
        )
        self.entry = entry
        self.settings = settings
        self.prices = prices
        self.data = {
            "timestamp": "",
            "cycle": "",
            "current_soc": None,
            "battery_voltage": None,
            "discharge": _pending_side(),
            "charge": _pending_side(),
            "is_discharging": False,
            "is_charging": False,
        }

        # tunables (tests override)
        self.write_delay: float = 1.0
        self.startup_delay: float = 30.0

        self.started_at: datetime = dt_util.utcnow()
        self._recalc_lock = asyncio.Lock()
        self._write_lock = asyncio.Lock()
        self._unsubs: list[CALLBACK_TYPE] = []
        self._startup_unsub: CALLBACK_TYPE | None = None
        self._flags: dict[str, bool] = {"discharge": False, "charge": False}
        self._safety_tripped: dict[str, bool] = {"discharge": False, "charge": False}
        self._suppress_wipe: set[str] = set()
        self._missing = 0
        self._lost_notified = False

    # ------------------------------------------------------------------
    # inverter entities / state helpers
    # ------------------------------------------------------------------

    def inverter_entity(self, role: str) -> str | None:
        device = self.entry.data.get(CONF_DEVICE)
        template = INVERTER_ENTITIES.get(role)
        if not device or template is None:
            return None
        return template.format(d=device)

    def _state(self, role: str) -> str | None:
        """State string of an inverter role, None if missing/unknown/unavailable."""
        entity_id = self.inverter_entity(role)
        if entity_id is None:
            return None
        st = self.hass.states.get(entity_id)
        if st is None or st.state in _BAD:
            return None
        return st.state

    def _side_roles(self, side: str) -> dict[str, str]:
        return {
            "switch": f"{side}_switch",
            "start": f"{side}_start",
            "end": f"{side}_end",
            "current": f"{side}_current",
            "cutoff": f"{side}_cutoff",
        }

    def _side_ready(self, side: str, only_wipe: bool = False) -> bool:
        keys = ("switch", "start", "end") if only_wipe else tuple(self._side_roles(side))
        roles = self._side_roles(side)
        return all(self._state(roles[k]) is not None for k in keys)

    @property
    def inverter_ready(self) -> bool:
        """Discharge-side slot entities plus battery SoC/voltage are all available."""
        return (
            self._side_ready("discharge")
            and self._state("battery_soc") is not None
            and self._state("battery_voltage") is not None
        )

    @property
    def battery_soc(self) -> float | None:
        return _to_float(self._state("battery_soc"))

    @property
    def battery_voltage(self) -> float | None:
        return _to_float(self._state("battery_voltage"))

    def _window_active(self, side: str) -> bool:
        sw = self._state(f"{side}_switch")
        st = self._state(f"{side}_start")
        en = self._state(f"{side}_end")
        if sw is None or st is None or en is None:
            return False
        now_t = dt_util.now().strftime("%H:%M")
        s, e = st[:5], en[:5]
        return sw == STATE_ON and s < e and s <= now_t < e

    @property
    def is_discharging(self) -> bool:
        return self._window_active("discharge")

    @property
    def is_charging(self) -> bool:
        return self._window_active("charge")

    def price_active(self, side: str) -> float | None:
        """Chart attribute: current price (lei/MWh) while active, else 0.

        Idle MUST be 0 (not today's minimum): a chart area is filled from the axis
        origin, so any other idle value draws a block while nothing is running.
        """
        if self._window_active(side):
            return getattr(self.prices, "current_price", None)
        return 0.0

    # ------------------------------------------------------------------
    # lifecycle
    # ------------------------------------------------------------------

    async def _async_update_data(self) -> dict:
        return self.data

    async def async_start(self) -> None:
        """Subscribe to all triggers."""
        self._flags = {s: self._window_active(s) for s in SIDES}

        self._unsubs.append(
            async_track_time_change(
                self.hass, self._on_recalc_tick, minute=list(range(0, 60, 5)), second=0
            )
        )
        self._unsubs.append(
            async_track_time_change(self.hass, self._on_minute_tick, second=0)
        )

        entities = [
            e
            for e in (
                self.inverter_entity(r)
                for r in (
                    "battery_soc",
                    "discharge_switch",
                    "discharge_start",
                    "discharge_end",
                    "charge_switch",
                    "charge_start",
                    "charge_end",
                )
            )
            if e
        ]
        if entities:
            self._unsubs.append(
                async_track_state_change_event(
                    self.hass, entities, self._on_inverter_state
                )
            )

        self._unsubs.append(self.settings.async_add_listener(self._on_setting))

        if self.hass.is_running:
            self._schedule_startup()
        else:
            self._unsubs.append(
                self.hass.bus.async_listen_once(
                    EVENT_HOMEASSISTANT_STARTED, self._on_ha_started
                )
            )

    async def async_stop(self) -> None:
        for unsub in self._unsubs:
            try:
                unsub()
            except (ValueError, KeyError):  # already fired (listen_once)
                pass
        self._unsubs.clear()
        if self._startup_unsub is not None:
            self._startup_unsub()
            self._startup_unsub = None

    # ------------------------------------------------------------------
    # triggers
    # ------------------------------------------------------------------

    @callback
    def _on_ha_started(self, _event: Event) -> None:
        self._schedule_startup()

    def _schedule_startup(self) -> None:
        if self.startup_delay <= 0:
            self.hass.async_create_task(self._async_startup_recalc())
            return

        @callback
        def _fire(_now: datetime) -> None:
            self._startup_unsub = None
            self.hass.async_create_task(self._async_startup_recalc())

        self._startup_unsub = async_call_later(self.hass, self.startup_delay, _fire)

    async def _async_startup_recalc(self) -> None:
        if self._any_auto():
            await self.async_recalculate()

    def _any_auto(self) -> bool:
        return bool(
            self.settings.get("auto_discharge") or self.settings.get("auto_charge")
        )

    @callback
    def _on_recalc_tick(self, now: datetime) -> None:
        if not self._any_auto():
            return
        interval = int(self.settings.get("recalc_interval_min") or 5)
        if interval <= 0:
            interval = 5
        if dt_util.as_local(now).minute % interval != 0:
            return
        self.hass.async_create_task(self.async_recalculate())

    @callback
    def _on_minute_tick(self, _now: datetime) -> None:
        self._refresh_flags(push=True)

    @callback
    def _on_inverter_state(self, _event: Event) -> None:
        self._refresh_flags(push=True)
        self.hass.async_create_task(self._async_check_safety())

    @callback
    def _refresh_flags(self, push: bool) -> None:
        """Recompute is_discharging/is_charging; recalc when a window ended."""
        new = {s: self._window_active(s) for s in SIDES}
        old = self._flags
        self._flags = new
        for side in SIDES:
            auto = self.settings.get(_SIDE_SETTINGS[side][0])
            if old[side] and not new[side] and auto:
                self.hass.async_create_task(self.async_recalculate())
                break
        if push:
            self._push()

    @callback
    def _push(self, data: dict | None = None) -> None:
        base = dict(data if data is not None else self.data)
        base["is_discharging"] = self._flags["discharge"]
        base["is_charging"] = self._flags["charge"]
        self.async_set_updated_data(base)

    # ------------------------------------------------------------------
    # settings listener
    # ------------------------------------------------------------------

    @callback
    def _on_setting(self, key: str, _old: Any, new: Any) -> None:
        if key in ("auto_discharge", "auto_charge"):
            side = "discharge" if key == "auto_discharge" else "charge"
            if new:
                self.hass.async_create_task(self._async_enable(key, side))
            else:
                self.hass.async_create_task(self._async_disable(key, side))
        elif key == "battery_min_soc":
            if self.settings.get("auto_discharge"):
                self.hass.async_create_task(self._async_push_cutoff())
            self.hass.async_create_task(self._async_check_safety())
        elif key == "charge_target_soc":
            self.hass.async_create_task(self._async_check_safety())

    async def _async_enable(self, key: str, side: str) -> None:
        if not self.inverter_ready:
            self._suppress_wipe.add(key)
            await self.settings.async_set(key, False)
            await self._notify(
                f"opcom_cannot_enable_{side}",
                f"OPCOM - Cannot enable Auto {side.capitalize()}",
                f"Auto {side.capitalize()} was turned off again: the inverter "
                "entities are not available. Check the inverter integration "
                "and try again.",
                always=True,
            )
            return
        await self.async_recalculate(manual=True)
        await self._async_check_safety()

    async def _async_disable(self, key: str, side: str) -> None:
        if key in self._suppress_wipe:
            self._suppress_wipe.discard(key)
        else:
            await self._wipe_side(side)
        self._safety_tripped[side] = False
        data = dict(self.data)
        data[side] = optimizer.clear_side_result(side)
        self._push(data)

    async def _async_push_cutoff(self) -> None:
        entity = self.inverter_entity("discharge_cutoff")
        if entity is None or self._state("discharge_cutoff") is None:
            return
        async with self._write_lock:
            await self._call(
                "number",
                "set_value",
                {"entity_id": entity, "value": float(self.settings.get("battery_min_soc"))},
            )

    # ------------------------------------------------------------------
    # safety
    # ------------------------------------------------------------------

    async def _async_check_safety(self) -> None:
        """Level-triggered SoC guards, wipe once per crossing."""
        soc = self.battery_soc
        min_soc = float(self.settings.get("battery_min_soc"))
        target = float(self.settings.get("charge_target_soc"))
        conds = {
            "discharge": bool(self.settings.get("auto_discharge"))
            and soc is not None
            and 0 <= soc < min_soc,
            "charge": bool(self.settings.get("auto_charge"))
            and soc is not None
            and soc > target,
        }
        for side in SIDES:
            if not conds[side]:
                self._safety_tripped[side] = False
                continue
            if self._safety_tripped[side]:
                continue
            self._safety_tripped[side] = True
            await self._wipe_side(side)
            if side == "discharge":
                msg = f"SoC {soc}% reached min threshold. Discharge disabled."
                title = "OPCOM - SAFETY: Discharge Stopped"
            else:
                msg = f"SoC {soc}% reached target. Charge disabled."
                title = "OPCOM - SAFETY: Charge Stopped"
            await self._notify(f"opcom_safety_{side}", title, msg)

    # ------------------------------------------------------------------
    # recalculation
    # ------------------------------------------------------------------

    def _build_params(self) -> optimizer.Params:
        g = self.settings.get
        return optimizer.Params(
            current_soc=self.battery_soc,
            capacity_ah=float(g("battery_capacity_ah")),
            battery_voltage=self.battery_voltage,
            min_soc=float(g("battery_min_soc")),
            max_discharge_a=float(g("battery_max_discharge_a")),
            min_price=float(g("min_price_threshold")),
            charge_target_soc=float(g("charge_target_soc")),
            max_charge_current_a=float(g("max_charge_current_a")),
            max_charge_price=float(g("max_charge_price")),
            discharge_extra_taxes=float(g("discharge_extra_taxes")),
            discharge_tva=float(g("discharge_tva")),
            charge_extra_taxes=float(g("charge_extra_taxes")),
            charge_tva=float(g("charge_tva")),
            auto_discharge=bool(g("auto_discharge")),
            auto_charge=bool(g("auto_charge")),
        )

    def _price_lists(self, now_local: datetime) -> tuple[list[float], list[float]]:
        data = getattr(self.prices, "data", None)
        today_day = now_local.date()
        out: list[list[float]] = []
        for attr, expected in (
            ("today", today_day),
            ("tomorrow", today_day + timedelta(days=1)),
        ):
            day = getattr(data, attr, None) if data is not None else None
            if day is not None and day.day == expected and day.prices:
                out.append(list(day.prices))
            else:
                out.append([])
        return out[0], out[1]

    def compute(self) -> dict:
        """Run the pure optimizer with the current inputs."""
        now_local = dt_util.now().astimezone(ZoneInfo(MARKET_TZ))
        today_prices, tomorrow_prices = self._price_lists(now_local)
        return optimizer.compute_schedule(
            today_prices,
            tomorrow_prices,
            now_local,
            self.settings.get("cycle_start_time"),
            MARKET_TZ,
            self._build_params(),
        )

    async def async_recalculate(self, manual: bool = False) -> None:
        """Compute, apply to the inverter and push. Never runs concurrently."""
        if self._recalc_lock.locked() and not manual:
            _LOGGER.debug("Recalculation already running, skipping trigger")
            return
        async with self._recalc_lock:
            await self._async_recalculate_locked()

    async def _async_recalculate_locked(self) -> None:
        ready = self.inverter_ready
        if ready:
            self._missing = 0
            self._lost_notified = False
        else:
            await self._async_handle_missing()

        result = self.compute()
        self._flags = {s: self._window_active(s) for s in SIDES}

        if not ready:
            # grace: schedule is published (optimizer reports skip), nothing written
            self._push(result)
            return

        for side in SIDES:
            if self.settings.get(_SIDE_SETTINGS[side][0]):
                await self._apply_side(side, result[side].get("periods") or [])
            else:
                await self._wipe_side(side)

        self._flags = {s: self._window_active(s) for s in SIDES}
        self._push(result)
        await self._async_check_safety()

        if self.settings.get("notifications"):
            await self._notify(
                NOTIF_SCHEDULE, "OPCOM Schedule", self._summary(result)
            )

    @staticmethod
    def _summary(result: dict) -> str:
        parts = []
        for side in SIDES:
            block = result.get(side) or {}
            status = block.get("status")
            if status == "ok":
                text = block.get("message")
            else:
                text = status or "N/A"
            parts.append(f"{side.capitalize()}: {text}")
        return f"[{dt_util.now().strftime('%H:%M')}] " + " | ".join(parts)

    async def _async_handle_missing(self) -> None:
        """Inverter grace: count, then switch autos off + one notification."""
        if not self._any_auto():
            return
        self._missing += 1
        if self._missing < MISSING_TICKS_TO_GIVE_UP:
            return
        if dt_util.utcnow() - self.started_at < STARTUP_GRACE:
            return
        for key in ("auto_discharge", "auto_charge"):
            if self.settings.get(key):
                self._suppress_wipe.add(key)
                await self.settings.async_set(key, False)
        if not self._lost_notified:
            self._lost_notified = True
            await self._notify(
                NOTIF_LOST,
                "OPCOM - Inverter No Longer Available",
                "The inverter has been unavailable for two consecutive "
                "recalculation cycles. Auto Discharge and Auto Charge have "
                "been turned off. Re-enable them when the inverter is back.",
                always=True,
            )

    # ------------------------------------------------------------------
    # inverter writes
    # ------------------------------------------------------------------

    async def _call(self, domain: str, service: str, data: dict) -> None:
        await self.hass.services.async_call(domain, service, data, blocking=True)

    async def _sleep(self) -> None:
        if self.write_delay > 0:
            await asyncio.sleep(self.write_delay)

    async def _apply_side(self, side: str, periods: list[dict]) -> bool:
        """Write the first period to slot 1 (or wipe). True if anything was written."""
        async with self._write_lock:
            if not periods:
                return await self._wipe_locked(side)
            return await self._apply_locked(side, periods[0])

    async def _wipe_side(self, side: str) -> bool:
        async with self._write_lock:
            return await self._wipe_locked(side)

    async def _apply_locked(self, side: str, window: dict) -> bool:
        if not self._side_ready(side):
            _LOGGER.debug("Inverter %s slot entities unavailable, skipping apply", side)
            return False
        roles = self._side_roles(side)
        ids = {k: self.inverter_entity(v) for k, v in roles.items()}
        _auto, current_key, cutoff_key = _SIDE_SETTINGS[side]
        want_current = float(self.settings.get(current_key))
        want_cutoff = float(self.settings.get(cutoff_key))
        exp_start = f"{window['start']}:00"
        exp_end = f"{window['end']}:00"

        act_start = self._state(roles["start"])
        act_end = self._state(roles["end"])
        act_switch = self._state(roles["switch"])
        act_current = _to_float(self._state(roles["current"]))
        act_cutoff = _to_float(self._state(roles["cutoff"]))

        if (
            act_start == exp_start
            and act_end == exp_end
            and act_current == want_current
            and act_cutoff == want_cutoff
            and act_switch == STATE_ON
        ):
            return False

        now_t = dt_util.now().strftime("%H:%M")
        active = (
            act_switch == STATE_ON
            and act_start != "00:00:00"
            and act_end != "00:00:00"
            and act_start[:5] <= now_t < act_end[:5]
        )
        if active:
            if act_end == exp_end:
                return False
            await self._call(
                "time", "set_value", {"entity_id": ids["end"], "time": exp_end}
            )
            return True

        writes: list[tuple[str, str, dict]] = [
            ("time", "set_value", {"entity_id": ids["start"], "time": exp_start}),
            ("time", "set_value", {"entity_id": ids["end"], "time": exp_end}),
            ("number", "set_value", {"entity_id": ids["current"], "value": want_current}),
            ("number", "set_value", {"entity_id": ids["cutoff"], "value": want_cutoff}),
            ("switch", "turn_on", {"entity_id": ids["switch"]}),
        ]
        await self._run_writes(writes)
        return True

    async def _wipe_locked(self, side: str) -> bool:
        if not self._side_ready(side, only_wipe=True):
            _LOGGER.debug("Inverter %s slot entities unavailable, skipping wipe", side)
            return False
        roles = self._side_roles(side)
        if (
            self._state(roles["switch"]) != STATE_ON
            and self._state(roles["start"]) == "00:00:00"
            and self._state(roles["end"]) == "00:00:00"
        ):
            return False  # already wiped
        ids = {k: self.inverter_entity(v) for k, v in roles.items()}
        writes: list[tuple[str, str, dict]] = [
            ("switch", "turn_off", {"entity_id": ids["switch"]}),
            ("time", "set_value", {"entity_id": ids["start"], "time": "00:00:00"}),
            ("time", "set_value", {"entity_id": ids["end"], "time": "00:00:00"}),
        ]
        await self._run_writes(writes)
        return True

    async def _run_writes(self, writes: list[tuple[str, str, dict]]) -> None:
        for i, (domain, service, data) in enumerate(writes):
            if i:
                await self._sleep()
            await self._call(domain, service, data)

    # ------------------------------------------------------------------
    # notifications
    # ------------------------------------------------------------------

    async def _notify(
        self,
        notification_id: str,
        title: str,
        message: str,
        always: bool = False,
    ) -> None:
        if not always and not self.settings.get("notifications"):
            return
        try:
            await self.hass.services.async_call(
                "persistent_notification",
                "create",
                {
                    "title": title,
                    "message": message,
                    "notification_id": notification_id,
                },
                blocking=True,
            )
        except HomeAssistantError:
            _LOGGER.debug("Could not create notification %s", notification_id)
