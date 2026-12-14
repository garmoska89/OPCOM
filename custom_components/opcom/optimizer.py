"""Pure battery schedule optimizer (port of ``scripts/opcom_battery_calc.py``).

No Home Assistant imports. Takes already-resolved price lists (lei/MWh, one
entry per 15-minute slot of the local market day) and returns plain dicts with
the same schema as the legacy JSON output.

Deliberate differences from the legacy script
---------------------------------------------
a) DST days work: a day may have 92/96/100 slots (the real count of the local
   day is derived from ``zoneinfo``); the legacy ``len == 96`` requirement is
   gone. A day list whose length does not match the real slot count of that
   local day is considered invalid and ignored.
b) A window crossing local midnight is split into two periods at 00:00 (the
   first one ends "23:59" like the legacy convention, the second starts
   "00:00"), so ``start < end`` always holds. The same split happens where the
   wall clock jumps backwards (fall-back hour). ``seq`` adjacency is still used
   for selection; the split only happens while building periods.
c) Missing SoC or battery voltage (``None``) yields a ``skip`` result instead of
   guessing 0 / 48.
d) The ``cycle`` string shows the real range, e.g. ``"14:00 to 14:00 (+1d)"``.

Dead legacy code (``merge_to_n_periods``, ``is_discharging``/``is_charging``
inputs) was dropped. Taxes only affect the money estimate; slot selection and
thresholds always use the raw spot price (lei/MWh).
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo

_SLOT = timedelta(minutes=15)
_UTC = timezone.utc


@dataclass(frozen=True)
class Slot:
    """One 15-minute tariff slot in the planning window."""

    seq: int  # consecutive position in the window; adjacent seq == adjacent in time
    start: datetime  # tz-aware local (market tz) start
    day: str  # "today" | "tomorrow"
    price: float  # lei/MWh


@dataclass
class Params:
    """Optimizer inputs (battery + settings)."""

    current_soc: float | None
    capacity_ah: float
    battery_voltage: float | None
    min_soc: float
    max_discharge_a: float
    min_price: float
    charge_target_soc: float
    max_charge_current_a: float
    max_charge_price: float
    discharge_extra_taxes: float = 0.0
    discharge_tva: float = 0.0
    charge_extra_taxes: float = 0.0
    charge_tva: float = 0.0
    auto_discharge: bool = True
    auto_charge: bool = False


# ---------------------------------------------------------------------------
# time helpers
# ---------------------------------------------------------------------------


def _as_tz(tz: str | ZoneInfo) -> ZoneInfo:
    return tz if isinstance(tz, ZoneInfo) else ZoneInfo(tz)


def _local_midnight_utc(d: date, tz: ZoneInfo) -> datetime:
    return datetime.combine(d, time(0, 0), tzinfo=tz).astimezone(_UTC)


def day_slot_count(d: date, tz: str | ZoneInfo) -> int:
    """Real number of 15-min slots of local day ``d`` (92 / 96 / 100)."""
    tzi = _as_tz(tz)
    start = _local_midnight_utc(d, tzi)
    end = _local_midnight_utc(d + timedelta(days=1), tzi)
    return int((end - start) / _SLOT)


def _day_slot_starts(d: date, n: int, tz: ZoneInfo) -> list[datetime]:
    """Local tz-aware slot starts; built from local midnight in UTC steps."""
    base = _local_midnight_utc(d, tz)
    return [(base + _SLOT * k).astimezone(tz) for k in range(n)]


def _cycle_hm(cycle_start: time | tuple[int, int]) -> tuple[int, int]:
    if isinstance(cycle_start, tuple):
        return int(cycle_start[0]), int(cycle_start[1])
    return cycle_start.hour, cycle_start.minute


def _interval_of_day(start: datetime) -> int:
    """0-based slot index of ``start`` inside its local day."""
    mid = _local_midnight_utc(start.date(), start.tzinfo)  # type: ignore[arg-type]
    return int((start.astimezone(_UTC) - mid) / _SLOT)


def _fmt(dt: datetime) -> str:
    return f"{dt.hour:02d}:{dt.minute:02d}"


def _slot_end_str(start: datetime) -> str:
    """End time (local wall clock) of the slot starting at ``start``.

    Legacy convention: the last slot of the day ends "23:59".
    """
    end = (start.astimezone(_UTC) + _SLOT).astimezone(start.tzinfo)
    if end.date() > start.date():
        return "23:59"
    if (end.hour, end.minute) <= (start.hour, start.minute):
        # fall-back hour: wall clock repeats, use plain wall arithmetic
        naive_end = start.replace(tzinfo=None) + _SLOT
        if naive_end.date() > start.date():
            return "23:59"
        return _fmt(naive_end)
    return _fmt(end)


# ---------------------------------------------------------------------------
# window
# ---------------------------------------------------------------------------


def build_window(
    today_prices: list[float] | None,
    tomorrow_prices: list[float] | None,
    now: datetime,
    cycle_start: time | tuple[int, int],
    tz: str | ZoneInfo,
    flt: str = "none",
    threshold: float = 0.0,
) -> list[Slot]:
    """Build the planning window from the slot containing ``now`` to cycle end.

    ``flt``: "above" keeps price >= threshold (discharge), "below" keeps
    price <= threshold (charge), anything else keeps all. ``seq`` increments
    for filtered-out slots too, so gaps split windows later.

    Cycle logic (legacy): if now's quarter-hour >= cycle start time -> rest of
    today from now's slot + tomorrow's slots before the cycle start; else today
    from now's slot up to the cycle start. The currently running slot is
    included.
    """
    tzi = _as_tz(tz)
    if now.tzinfo is None:
        now = now.replace(tzinfo=tzi)
    now_local = now.astimezone(tzi)
    ch, cm = _cycle_hm(cycle_start)

    today = now_local.date()
    tomorrow = today + timedelta(days=1)

    now_interval = now_local.hour * 4 + now_local.minute // 15
    cycle_interval = ch * 4 + cm // 15
    cycle_day = tomorrow if now_interval >= cycle_interval else today
    cycle_end = datetime.combine(cycle_day, time(ch, cm), tzinfo=tzi).astimezone(_UTC)

    now_floor = datetime.fromtimestamp(
        int(now_local.timestamp()) // 900 * 900, tz=_UTC
    )

    def price_ok(price: float) -> bool:
        if flt == "above":
            return price >= threshold
        if flt == "below":
            return price <= threshold
        return True

    window: list[Slot] = []
    seq = 0
    for label, d, prices in (
        ("today", today, today_prices),
        ("tomorrow", tomorrow, tomorrow_prices),
    ):
        if not prices or len(prices) != day_slot_count(d, tzi):
            continue
        for start, price in zip(_day_slot_starts(d, len(prices), tzi), prices):
            start_utc = start.astimezone(_UTC)
            if start_utc < now_floor or start_utc >= cycle_end:
                continue
            if price_ok(price):
                window.append(Slot(seq, start, label, float(price)))
            seq += 1
    return window


# ---------------------------------------------------------------------------
# selection / periods
# ---------------------------------------------------------------------------


def _group_consecutive(entries: list[Slot]) -> list[list[Slot]]:
    if not entries:
        return []
    groups = [[entries[0]]]
    for prev, cur in zip(entries, entries[1:]):
        if cur.seq == prev.seq + 1:
            groups[-1].append(cur)
        else:
            groups.append([cur])
    return groups


def _split_group(group: list[Slot]) -> list[list[Slot]]:
    """Split at local midnight and where the wall clock jumps backwards (fix b)."""
    parts = [[group[0]]]
    for prev, cur in zip(group, group[1:]):
        new_day = cur.start.date() != prev.start.date()
        fell_back = cur.start.utcoffset() < prev.start.utcoffset()  # type: ignore[operator]
        if new_day or fell_back:
            parts.append([cur])
        else:
            parts[-1].append(cur)
    return parts


def _build_periods(
    groups: list[list[Slot]],
    energy_per_slot: float,
    total_energy_kwh: float,
    extra_taxes: float,
    tva: float,
) -> tuple[list[dict], float, float, list[int]]:
    """One period per (midnight-split) group of consecutive slots.

    Money per slot = slot_energy * (price/1000 + extra_taxes) * (1 + tva/100);
    avg_price stays the raw spot price (lei/MWh).
    """
    tva_mul = 1.0 + tva / 100.0
    periods: list[dict] = []
    total_money = 0.0
    total_kwh = 0.0
    intervals: list[int] = []
    remaining = total_energy_kwh

    parts = [part for g in groups for part in _split_group(g)]
    for slot_num, part in enumerate(parts, 1):
        n = len(part)
        period_kwh = max(min(n * energy_per_slot, remaining), 0.0)

        money = 0.0
        for i, s in enumerate(part):
            if i * energy_per_slot >= remaining:
                break
            slot_energy = min(energy_per_slot, remaining - i * energy_per_slot)
            money += slot_energy * (s.price / 1000.0 + extra_taxes) * tva_mul

        avg_price = sum(s.price for s in part) / n
        periods.append(
            {
                "slot": slot_num,
                "start": _fmt(part[0].start),
                "end": _slot_end_str(part[-1].start),
                "day": "/".join(sorted({s.day for s in part})),
                "intervals": n,
                "real_intervals": n,
                "gap_intervals": 0,
                "kwh": round(period_kwh, 2),
                "avg_price": round(avg_price, 2),
                "money_lei": round(money, 2),
                "enabled": True,
            }
        )
        total_money += money
        total_kwh += period_kwh
        remaining -= period_kwh
        intervals.extend(_interval_of_day(s.start) for s in part)
    return periods, total_money, total_kwh, intervals


def _period_msgs(periods: list[dict]) -> str:
    return " | ".join(
        f"W{p['slot']}: {p['start']}-{p['end']} ({p['day']}, "
        f"{p['real_intervals']} slots, ~{p['money_lei']:.1f} lei)"
        for p in periods
    )


def _unavailable() -> dict:
    # fix c: never guess 0 / 48
    return {
        "status": "skip",
        "message": "SoC or battery voltage unavailable",
        "periods": [],
    }


def clear_side_result(side: str) -> dict:
    """The "disabled" block for one side ('charge' or 'discharge')."""
    return {"status": "disabled", "message": f"Auto {side} is off", "periods": []}


# ---------------------------------------------------------------------------
# discharge / charge
# ---------------------------------------------------------------------------


def calculate_discharge(window: list[Slot], p: Params) -> dict:
    """Discharge plan: most expensive N slots among price >= min_price.

    ``window`` should come from ``build_window(..., "above", p.min_price)``; the
    filter is re-applied here (idempotent) as a safety net.
    """
    if p.current_soc is None or p.battery_voltage is None:
        return _unavailable()
    soc, voltage = p.current_soc, p.battery_voltage

    if soc <= p.min_soc:
        return {
            "status": "skip",
            "message": f"SoC {soc}% <= min {p.min_soc}%",
            "periods": [],
        }

    usable_ah = (soc - p.min_soc) / 100.0 * p.capacity_ah
    usable_kwh = usable_ah * voltage / 1000.0
    max_power_kw = p.max_discharge_a * voltage / 1000.0
    energy_per_slot = max_power_kw * 0.25

    if energy_per_slot <= 0:
        return {
            "status": "error",
            "message": "Discharge energy per slot is zero",
            "periods": [],
        }

    slots_needed = math.ceil(usable_kwh / energy_per_slot)

    win = [s for s in window if s.price >= p.min_price]
    if not win:
        return {
            "status": "skip",
            "message": "No discharge intervals available",
            "periods": [],
        }

    # sorted() is stable (also with reverse=True): ties keep window order
    selected = sorted(win, key=lambda s: s.price, reverse=True)[:slots_needed]
    selected.sort(key=lambda s: s.seq)
    groups = _group_consecutive(selected)

    periods, revenue, kwh, intervals = _build_periods(
        groups,
        energy_per_slot,
        usable_kwh,
        p.discharge_extra_taxes,
        p.discharge_tva,
    )
    return {
        "status": "ok",
        "usable_kwh": round(usable_kwh, 2),
        "usable_ah": round(usable_ah, 1),
        "slots_needed": slots_needed,
        "slots_scheduled": len(intervals),
        "max_power_kw": round(max_power_kw, 2),
        "energy_per_slot_kwh": round(energy_per_slot, 2),
        "window_intervals": len(win),
        "windows_count": len(periods),
        "periods": periods,
        "total_revenue_lei": round(revenue, 2),
        "total_kwh": round(kwh, 2),
        "intervals_used": intervals,
        "message": _period_msgs(periods) or "No discharge windows",
    }


def calculate_charge(window: list[Slot], p: Params) -> dict:
    """Charge plan: cheapest N slots among price <= max_charge_price.

    ``window`` should come from ``build_window(..., "below", p.max_charge_price)``.
    """
    if p.current_soc is None or p.battery_voltage is None:
        return _unavailable()
    soc, voltage = p.current_soc, p.battery_voltage
    target = p.charge_target_soc

    if soc >= target:
        return {
            "status": "skip",
            "message": f"SoC {soc}% >= target {target}%",
            "periods": [],
        }

    needed_ah = (target - soc) / 100.0 * p.capacity_ah
    needed_kwh = needed_ah * voltage / 1000.0
    max_power_kw = p.max_charge_current_a * voltage / 1000.0
    energy_per_slot = max_power_kw * 0.25

    if energy_per_slot <= 0:
        return {
            "status": "error",
            "message": "Charge energy per slot is zero",
            "periods": [],
        }

    slots_needed = math.ceil(needed_kwh / energy_per_slot)

    win = [s for s in window if s.price <= p.max_charge_price]
    if not win:
        return {
            "status": "skip",
            "message": "No charge intervals available (all above max price)",
            "periods": [],
        }

    selected = sorted(win, key=lambda s: s.price)[:slots_needed]
    selected.sort(key=lambda s: s.seq)
    groups = _group_consecutive(selected)

    periods, cost, kwh, intervals = _build_periods(
        groups,
        energy_per_slot,
        needed_kwh,
        p.charge_extra_taxes,
        p.charge_tva,
    )
    return {
        "status": "ok",
        "needed_kwh": round(needed_kwh, 2),
        "needed_ah": round(needed_ah, 1),
        "target_soc": target,
        "slots_needed": slots_needed,
        "slots_scheduled": len(intervals),
        "max_power_kw": round(max_power_kw, 2),
        "energy_per_slot_kwh": round(energy_per_slot, 2),
        "window_intervals": len(win),
        "windows_count": len(periods),
        "periods": periods,
        "total_cost_lei": round(cost, 2),
        "total_kwh": round(kwh, 2),
        "intervals_used": intervals,
        "message": _period_msgs(periods) or "No charge windows",
    }


# ---------------------------------------------------------------------------
# top level
# ---------------------------------------------------------------------------


def compute_schedule(
    today_prices: list[float] | None,
    tomorrow_prices: list[float] | None,
    now: datetime,
    cycle_start: time | tuple[int, int],
    tz: str | ZoneInfo,
    p: Params,
) -> dict[str, Any]:
    """Full schedule dict (same schema as the legacy JSON)."""
    tzi = _as_tz(tz)
    if now.tzinfo is None:
        now = now.replace(tzinfo=tzi)
    now_local = now.astimezone(tzi)
    ch, cm = _cycle_hm(cycle_start)

    if p.auto_discharge:
        win = build_window(
            today_prices, tomorrow_prices, now_local, cycle_start, tzi, "above", p.min_price
        )
        discharge = calculate_discharge(win, p)
    else:
        discharge = clear_side_result("discharge")

    if p.auto_charge:
        win = build_window(
            today_prices,
            tomorrow_prices,
            now_local,
            cycle_start,
            tzi,
            "below",
            p.max_charge_price,
        )
        charge = calculate_charge(win, p)
    else:
        charge = clear_side_result("charge")

    return {
        "timestamp": _fmt(now_local),
        # fix d: real range, not the start repeated
        "cycle": f"{ch:02d}:{cm:02d} to {ch:02d}:{cm:02d} (+1d)",
        "current_soc": p.current_soc,
        "battery_voltage": p.battery_voltage,
        "discharge": discharge,
        "charge": charge,
    }
