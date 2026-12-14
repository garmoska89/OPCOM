"""Energy / money ledger fed from the grid power sensors.

The ledger integrates the (summed) grid power of the configured entities into
15-minute slots (``money.SlotIntegrator``), prices every closed slot with the
OPCOM spot price and stores raw (untaxed) money per slot. Taxes are applied
only when a report is read, so tax changes never need a rebuild.

Sign convention: +W = import, -W = export (``CONF_INVERT_GRID_SIGN`` flips).
"""

from __future__ import annotations

import logging
import math
from collections.abc import Callable
from datetime import date, datetime, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.core import Event, HomeAssistant, State, callback
from homeassistant.helpers.event import (
    async_track_state_change_event,
    async_track_time_interval,
)
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

from . import money, prices as prices_mod
from .const import (
    CONF_GRID_POWER_ENTITIES,
    CONF_INVERT_GRID_SIGN,
    MARKET_TZ,
    STORAGE_KEY_LEDGER,
    STORAGE_VERSION,
)
from .settings import TAX_KEYS, OpcomSettings

_LOGGER = logging.getLogger(__name__)

TICK_INTERVAL = timedelta(seconds=60)
SAVE_DELAY_S = 30.0
KEEP_DAYS = 400
BACKFILL_MAX_HOLD_S = 3600.0
_MARKET_TZ = ZoneInfo(MARKET_TZ)


def _parse_power(state: State | None) -> float | None:
    """Numeric power in W of a state, None if unknown/unavailable/not numeric."""
    if state is None or state.state in (STATE_UNKNOWN, STATE_UNAVAILABLE, None, ""):
        return None
    try:
        value = float(state.state)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(value):
        return None
    unit = (state.attributes.get("unit_of_measurement") or "").strip()
    if unit == "kW":
        value *= 1000.0
    return value


def _sum_known(values: dict[str, float | None]) -> float | None:
    """Sum of known values; None only when there is no known value at all."""
    known = [v for v in values.values() if v is not None]
    return sum(known) if known else None


class OpcomLedger:
    """Accumulates grid energy / money per slot and serves reports."""

    def __init__(
        self,
        hass: HomeAssistant,
        entry: ConfigEntry,
        settings: OpcomSettings,
        prices: Any,
    ) -> None:
        self.hass = hass
        self.entry = entry
        self.settings = settings
        self.prices = prices
        self._store: Store = Store(
            hass, STORAGE_VERSION, f"{STORAGE_KEY_LEDGER}.{entry.entry_id}"
        )
        self._ledger: dict[str, Any] = {}
        self._invert = bool(self._conf(CONF_INVERT_GRID_SIGN, False))
        self._integrator = money.SlotIntegrator(invert=self._invert)
        self._powers: dict[str, float | None] = {}
        self._last_sample_ts: float | None = None
        self._selected_day: date | None = None
        self._listeners: list[Callable[[], None]] = []
        self._unsubs: list[Callable[[], None]] = []
        self._started = False

    # ------------------------------------------------------------------
    # config helpers
    # ------------------------------------------------------------------

    def _conf(self, key: str, default: Any = None) -> Any:
        if key in self.entry.options:
            return self.entry.options[key]
        return self.entry.data.get(key, default)

    @property
    def entities(self) -> list[str]:
        ents = self._conf(CONF_GRID_POWER_ENTITIES, []) or []
        if isinstance(ents, str):
            ents = [ents]
        return list(ents)

    # ------------------------------------------------------------------
    # persistence
    # ------------------------------------------------------------------

    def _today_key(self) -> str:
        return money.local_day_key(dt_util.utcnow().timestamp())

    def _data_to_save(self) -> dict[str, Any]:
        return {"ledger": self._ledger, "integrator": self._integrator.to_dict()}

    def _schedule_save(self) -> None:
        self._store.async_delay_save(self._data_to_save, SAVE_DELAY_S)

    async def async_load(self) -> None:
        data = await self._store.async_load() or {}
        ledger = data.get("ledger")
        self._ledger = (
            money.prune_ledger(ledger, self._today_key(), KEEP_DAYS)
            if isinstance(ledger, dict)
            else {}
        )
        self._integrator = money.SlotIntegrator.from_dict(
            data.get("integrator"), invert=self._invert
        )

    # ------------------------------------------------------------------
    # listeners
    # ------------------------------------------------------------------

    def async_add_listener(self, cb: Callable[[], None]) -> Callable[[], None]:
        self._listeners.append(cb)

        def _remove() -> None:
            if cb in self._listeners:
                self._listeners.remove(cb)

        return _remove

    @callback
    def _notify(self) -> None:
        for cb in list(self._listeners):
            try:
                cb()
            except Exception:  # noqa: BLE001
                _LOGGER.exception("Ledger listener failed")

    # ------------------------------------------------------------------
    # live feed
    # ------------------------------------------------------------------

    async def async_start(self) -> None:
        if self._started:
            return
        self._started = True
        ents = self.entities
        for ent in ents:
            self._powers[ent] = _parse_power(self.hass.states.get(ent))
        if ents:
            self._unsubs.append(
                async_track_state_change_event(self.hass, ents, self._on_state_change)
            )
        self._unsubs.append(
            async_track_time_interval(self.hass, self._on_tick, TICK_INTERVAL)
        )
        self._unsubs.append(
            self.settings.async_add_listener(self._on_setting_changed)
        )
        # seed the integrator with the current values
        self._sample(dt_util.utcnow().timestamp())
        self._flush(dt_util.utcnow().timestamp())

    def _sample(self, ts: float) -> None:
        if self._last_sample_ts is not None:
            ts = max(ts, self._last_sample_ts)
        self._integrator.add_sample(ts, _sum_known(self._powers))
        self._last_sample_ts = ts

    @callback
    def _on_state_change(self, event: Event) -> None:
        ent = event.data["entity_id"]
        new_state: State | None = event.data.get("new_state")
        self._powers[ent] = _parse_power(new_state)
        ts = (
            new_state.last_updated.timestamp()
            if new_state is not None
            else dt_util.utcnow().timestamp()
        )
        self._sample(ts)
        self._flush(dt_util.utcnow().timestamp())

    @callback
    def _on_tick(self, _now: datetime) -> None:
        now_ts = dt_util.utcnow().timestamp()
        self._sample(now_ts)
        self._flush(now_ts)

    @callback
    def _on_setting_changed(self, key: str, _old: Any, _new: Any) -> None:
        if key in TAX_KEYS:
            self._notify()

    # ------------------------------------------------------------------
    # pricing / recording
    # ------------------------------------------------------------------

    def _spot_price(self, slot_start_ts: float) -> float | None:
        """Spot price (lei/MWh) at a slot start, None if unknown."""
        data = getattr(self.prices, "data", None)
        if data is None:
            return None
        dt = datetime.fromtimestamp(slot_start_ts, tz=timezone.utc)
        local_day = dt.astimezone(_MARKET_TZ).date()
        for day in (getattr(data, "today", None), getattr(data, "tomorrow", None)):
            if day is not None and day.day == local_day:
                return prices_mod.price_at(day, dt)
        return None

    def _record(self, results: list[money.SlotResult], *, skip_existing: bool = False) -> int:
        n = 0
        for res in results:
            day_key = money.local_day_key(res.slot_start_ts)
            if skip_existing:
                if res.missing:
                    continue
                rec = self._ledger.get(day_key)
                if rec and money.slot_key(res.slot_start_ts) in rec.get("slots", {}):
                    continue
            spot = self._spot_price(res.slot_start_ts)
            price_kwh = None if spot is None else spot / 1000.0
            money.record_slot(
                self._ledger,
                day_key,
                res.slot_start_ts,
                res.net_kwh,
                price_kwh,
                res.missing,
            )
            n += 1
        return n

    def _flush(self, now_ts: float) -> None:
        results = self._integrator.flush(now_ts)
        if results:
            self._record(results)
            self._notify()
        self._schedule_save()

    # ------------------------------------------------------------------
    # stop
    # ------------------------------------------------------------------

    async def async_stop(self) -> None:
        for unsub in self._unsubs:
            try:
                unsub()
            except Exception:  # noqa: BLE001
                _LOGGER.debug("Unsubscribe failed", exc_info=True)
        self._unsubs.clear()
        if self._started:
            self._started = False
            now_ts = dt_util.utcnow().timestamp()
            self._sample(now_ts)
            results = self._integrator.flush(now_ts)
            if results:
                self._record(results)
        await self._store.async_save(self._data_to_save())

    async_shutdown = async_stop

    # ------------------------------------------------------------------
    # read API
    # ------------------------------------------------------------------

    def _taxes(self) -> money.Taxes:
        g = self.settings.get
        return money.Taxes(
            charge_extra=float(g("charge_extra_taxes")),
            charge_tva=float(g("charge_tva")),
            discharge_extra=float(g("discharge_extra_taxes")),
            discharge_tva=float(g("discharge_tva")),
        )

    def _today(self) -> date:
        return date.fromisoformat(self._today_key())

    @property
    def ledger(self) -> dict[str, Any]:
        return self._ledger

    def day_report(self, day: date) -> dict[str, Any]:
        return money.day_report(self._ledger, day.isoformat(), self._taxes())

    def month_report(self, ym: str) -> dict[str, Any]:
        today = self._today()
        up_to = today if ym[:7] == today.isoformat()[:7] else None
        return money.month_report(self._ledger, ym[:7], self._taxes(), up_to)

    def today_live(self) -> tuple[float, float, float]:
        """(revenue, cost, profit) of today, closed slots only."""
        return money.live_today_money(
            self._ledger.get(self._today_key()), self._taxes()
        )

    def today_energy(self) -> tuple[float, float]:
        """(export_kwh, import_kwh) of today, closed slots only."""
        rec = self._ledger.get(self._today_key()) or {}
        return (
            round(float(rec.get("export_kwh", 0.0)), 3),
            round(float(rec.get("import_kwh", 0.0)), 3),
        )

    @property
    def selected_day(self) -> date:
        return self._selected_day or self._today()

    async def async_set_selected_day(self, day: date) -> None:
        self._selected_day = day
        self._notify()

    # ------------------------------------------------------------------
    # backfill from the recorder (best effort)
    # ------------------------------------------------------------------

    async def async_backfill(self, days: int) -> None:
        """Rebuild missed slots of the past ``days`` days from recorder history."""
        try:
            await self._async_backfill(int(days))
        except Exception:  # noqa: BLE001
            _LOGGER.warning("Ledger backfill failed", exc_info=True)

    async def _async_backfill(self, days: int) -> None:
        if days <= 0 or "recorder" not in self.hass.config.components:
            return
        ents = self.entities
        if not ents:
            return
        from homeassistant.components.recorder import get_instance
        from homeassistant.components.recorder.history import (
            state_changes_during_period,
        )

        end = dt_util.utcnow()
        start = end - timedelta(days=days)
        events: list[tuple[float, str, float | None]] = []
        instance = get_instance(self.hass)
        for ent in ents:
            hist = await instance.async_add_executor_job(
                lambda e=ent: state_changes_during_period(
                    self.hass, start, end, e,
                    no_attributes=False, include_start_time_state=True,
                )
            )
            for st in hist.get(ent, []):
                events.append((st.last_updated.timestamp(), ent, _parse_power(st)))
        if not events:
            return
        events.sort(key=lambda x: x[0])
        integ = money.SlotIntegrator(
            max_hold_s=BACKFILL_MAX_HOLD_S, invert=self._invert
        )
        powers: dict[str, float | None] = {}
        for ts, ent, value in events:
            powers[ent] = value
            integ.add_sample(ts, _sum_known(powers))
        results = integ.flush(end.timestamp())
        n = self._record(results, skip_existing=True)
        if n:
            _LOGGER.debug("Ledger backfill recorded %d slots", n)
            self._schedule_save()
            self._notify()
