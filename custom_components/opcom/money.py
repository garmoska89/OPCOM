"""Pure maths for the per-slot energy / money ledger (no Home Assistant imports).

Ledger model (JSON serialisable, one record per local day)::

    ledger = {
        "2026-03-14": {
            "export_kwh": 1.2, "import_kwh": 0.5,
            "export_raw": 0.9, "import_raw": 0.4,      # spot only, lei, NO taxes
            "slots_missing": 0, "slots_missing_price": 0,
            "slots": {
                "2026-03-14T10:15:00+00:00": {"e": 0.3, "i": 0.0, "er": 0.2, "ir": 0.0},
                # optional flags on a slot: "m": 1 (sensor data missing),
                #                           "mp": 1 (no price available)
            },
        },
    }

Raw money is ``sum(kWh * spot_lei_per_kWh)``. Taxes are applied only when a
report is built, so changing them never requires a rebuild.

Sign convention: grid net power with ``invert=False`` means +W = IMPORT
(consumption), -W = EXPORT (injection). ``invert=True`` flips it.
"""

from __future__ import annotations

import copy
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from typing import Any, NamedTuple
from zoneinfo import ZoneInfo

SLOT_SECONDS = 900
MIN_COVERAGE_RATIO = 0.5  # slot with less coverage is reported as missing
DEFAULT_MAX_HOLD_S = 900.0
MAX_BACKFILL_SLOTS = 672  # 7 days of empty slots reported at most per flush
MARKET_TZ = "Europe/Bucharest"


# ---------------------------------------------------------------------------
# Taxes
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Taxes:
    """Extra taxes (RON/kWh) and TVA (%) for charge (import) / discharge (export)."""

    charge_extra: float = 0.0
    charge_tva: float = 0.0
    discharge_extra: float = 0.0
    discharge_tva: float = 0.0


def apply_taxes(money_raw: float, kwh: float, extra: float, tva: float) -> float:
    """``(money_raw + extra * kwh) * (1 + tva / 100)``; money_raw = sum(kwh * spot)."""
    return (money_raw + extra * kwh) * (1.0 + tva / 100.0)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def energy_per_slot_from_power(
    power_w: float, seconds: float = SLOT_SECONDS, invert: bool = False
) -> float:
    """kWh for a constant power over ``seconds`` (+import / -export by default)."""
    kwh = power_w * seconds / 3600.0 / 1000.0
    return -kwh if invert else kwh


def slot_start_of(ts: float) -> float:
    """Start (unix) of the 15-minute slot containing ``ts``."""
    return float(int(ts // SLOT_SECONDS) * SLOT_SECONDS)


def slot_key(slot_start_ts: float) -> str:
    """ISO string (UTC) of a slot start."""
    return datetime.fromtimestamp(slot_start_ts, tz=timezone.utc).isoformat()


def slot_ts_from_key(key: str) -> float:
    """Inverse of :func:`slot_key`."""
    return datetime.fromisoformat(key).timestamp()


def local_day_key(ts: float, tz_name: str = MARKET_TZ) -> str:
    """'YYYY-MM-DD' of ``ts`` in the given zone (day of the slot START)."""
    return datetime.fromtimestamp(ts, tz=ZoneInfo(tz_name)).date().isoformat()


def _r(value: float, digits: int) -> float:
    # round() then +0.0 normalises -0.0
    return round(value, digits) + 0.0


# ---------------------------------------------------------------------------
# Slot integrator
# ---------------------------------------------------------------------------


class SlotResult(NamedTuple):
    """A closed 15-minute slot.

    ``net_kwh`` is +import / -export (after the invert flag) of the *measured*
    portion; ``covered_seconds`` is how many of the 900 s had valid data.
    """

    slot_start_ts: float
    net_kwh: float
    covered_seconds: float

    @property
    def missing(self) -> bool:
        return self.covered_seconds < MIN_COVERAGE_RATIO * SLOT_SECONDS


class SlotIntegrator:
    """Accumulate stepped power samples into 15-minute slots.

    A sample's value holds until the next sample but never longer than
    ``max_hold_s`` after its own timestamp (afterwards it is a gap). ``None``
    (unavailable) starts a gap. Samples arriving out of order are ignored.
    """

    def __init__(
        self, max_hold_s: float = DEFAULT_MAX_HOLD_S, invert: bool = False
    ) -> None:
        self.max_hold_s = float(max_hold_s)
        self.invert = bool(invert)
        self._last_ts: float | None = None
        self._last_power: float | None = None
        self._acc_ts: float | None = None  # integrated up to here
        # slot_start -> [raw_kwh (+W direction), covered_seconds]
        self._slots: dict[int, list[float]] = {}
        self._next_slot: int | None = None  # next slot start to report

    # -- internal ----------------------------------------------------------

    def _add_interval(self, start: float, end: float, power_w: float) -> None:
        t = start
        while t < end:
            slot = int(t // SLOT_SECONDS) * SLOT_SECONDS
            seg_end = min(end, slot + SLOT_SECONDS)
            sec = seg_end - t
            acc = self._slots.setdefault(slot, [0.0, 0.0])
            acc[0] += power_w * sec / 3600.0 / 1000.0
            acc[1] += sec
            t = seg_end

    def _advance(self, to_ts: float) -> None:
        if self._last_ts is None or self._acc_ts is None:
            return
        if self._last_power is not None:
            end = min(to_ts, self._last_ts + self.max_hold_s)
            start = max(self._acc_ts, self._last_ts)
            if end > start:
                self._add_interval(start, end, self._last_power)
                self._acc_ts = end

    # -- public ------------------------------------------------------------

    def add_sample(self, ts: float, power_w: float | None) -> None:
        """Register a power reading (W) at unix time ``ts``; None = unavailable."""
        ts = float(ts)
        if self._last_ts is not None and ts < self._last_ts:
            return  # out-of-order, ignore
        if self._last_ts is not None:
            self._advance(ts)
        if self._next_slot is None:
            self._next_slot = int(ts // SLOT_SECONDS) * SLOT_SECONDS
        self._last_ts = ts
        self._last_power = None if power_w is None else float(power_w)
        self._acc_ts = ts

    def flush(self, now_ts: float) -> list[SlotResult]:
        """Return (and drop) all slots with ``slot_end <= now_ts``.

        Slots between the previous report and now that received no data are
        returned too (covered 0 -> ``missing``), capped at 7 days. The open
        slot state is kept.
        """
        now_ts = float(now_ts)
        self._advance(now_ts)
        if self._next_slot is None:
            return []
        last_closed = int(now_ts // SLOT_SECONDS) * SLOT_SECONDS  # start of open slot
        first = max(self._next_slot, last_closed - MAX_BACKFILL_SLOTS * SLOT_SECONDS)
        out: list[SlotResult] = []
        for slot in range(first, last_closed, SLOT_SECONDS):
            raw, cov = self._slots.pop(slot, [0.0, 0.0])
            net = -raw if self.invert else raw
            out.append(SlotResult(float(slot), net + 0.0, cov))
        # drop anything older than the reported range that is still around
        for slot in [s for s in self._slots if s < last_closed]:
            del self._slots[slot]
        if last_closed > self._next_slot:
            self._next_slot = last_closed
        return out

    # -- serialisation -----------------------------------------------------

    def to_dict(self) -> dict[str, Any]:
        return {
            "max_hold_s": self.max_hold_s,
            "invert": self.invert,
            "last_ts": self._last_ts,
            "last_power": self._last_power,
            "acc_ts": self._acc_ts,
            "next_slot": self._next_slot,
            "slots": {str(k): [v[0], v[1]] for k, v in self._slots.items()},
        }

    @classmethod
    def from_dict(
        cls,
        data: dict[str, Any] | None,
        *,
        invert: bool | None = None,
        max_hold_s: float | None = None,
    ) -> SlotIntegrator:
        data = data or {}
        obj = cls(
            max_hold_s=(
                max_hold_s
                if max_hold_s is not None
                else data.get("max_hold_s", DEFAULT_MAX_HOLD_S)
            ),
            invert=invert if invert is not None else data.get("invert", False),
        )
        obj._last_ts = data.get("last_ts")
        obj._last_power = data.get("last_power")
        obj._acc_ts = data.get("acc_ts")
        obj._next_slot = data.get("next_slot")
        obj._slots = {
            int(k): [float(v[0]), float(v[1])]
            for k, v in (data.get("slots") or {}).items()
        }
        return obj


# ---------------------------------------------------------------------------
# Ledger
# ---------------------------------------------------------------------------


def _recompute_day(rec: dict[str, Any]) -> None:
    ex = im = exr = imr = 0.0
    miss = miss_p = 0
    for s in rec["slots"].values():
        ex += s.get("e", 0.0)
        im += s.get("i", 0.0)
        exr += s.get("er", 0.0)
        imr += s.get("ir", 0.0)
        miss += 1 if s.get("m") else 0
        miss_p += 1 if s.get("mp") else 0
    rec["export_kwh"] = _r(ex, 6)
    rec["import_kwh"] = _r(im, 6)
    rec["export_raw"] = _r(exr, 6)
    rec["import_raw"] = _r(imr, 6)
    rec["slots_missing"] = miss
    rec["slots_missing_price"] = miss_p


def record_slot(
    ledger: dict[str, Any],
    day_key: str,
    slot_start_ts: float,
    net_kwh: float,
    price_lei_per_kwh: float | None,
    slot_missing: bool,
) -> None:
    """Record a closed slot into ``ledger`` (mutates it). Idempotent per slot.

    ``net_kwh`` > 0 is import, <= 0 export. A missing slot (sensor data
    insufficient) adds no energy/money (legacy behaviour) and increments
    ``slots_missing``. ``price_lei_per_kwh=None`` counts the kWh but adds no
    money and increments ``slots_missing_price``.
    """
    rec = ledger.get(day_key)
    if rec is None:
        rec = {
            "export_kwh": 0.0,
            "import_kwh": 0.0,
            "export_raw": 0.0,
            "import_raw": 0.0,
            "slots_missing": 0,
            "slots_missing_price": 0,
            "slots": {},
        }
        ledger[day_key] = rec
    rec.setdefault("slots", {})

    slot: dict[str, Any] = {"e": 0.0, "i": 0.0, "er": 0.0, "ir": 0.0}
    if slot_missing:
        slot["m"] = 1
    else:
        if price_lei_per_kwh is None:
            slot["mp"] = 1
        if net_kwh > 0:
            slot["i"] = _r(net_kwh, 6)
            if price_lei_per_kwh is not None:
                slot["ir"] = _r(net_kwh * price_lei_per_kwh, 6)
        elif net_kwh < 0:
            kwh = -net_kwh
            slot["e"] = _r(kwh, 6)
            if price_lei_per_kwh is not None:
                slot["er"] = _r(kwh * price_lei_per_kwh, 6)
    rec["slots"][slot_key(slot_start_ts)] = slot
    _recompute_day(rec)


def _day_values(rec: dict[str, Any] | None, taxes: Taxes) -> tuple[float, ...]:
    """(export_kwh, import_kwh, revenue, cost, slots_missing), unrounded money."""
    if not rec:
        return 0.0, 0.0, 0.0, 0.0, 0
    ex = float(rec.get("export_kwh", 0.0))
    im = float(rec.get("import_kwh", 0.0))
    rev = apply_taxes(
        float(rec.get("export_raw", 0.0)), ex, taxes.discharge_extra, taxes.discharge_tva
    )
    cost = apply_taxes(
        float(rec.get("import_raw", 0.0)), im, taxes.charge_extra, taxes.charge_tva
    )
    return ex, im, rev, cost, int(rec.get("slots_missing", 0))


def day_report(ledger: dict[str, Any], day_key: str, taxes: Taxes) -> dict[str, Any]:
    """Taxed report for one day (zeros if absent)."""
    ex, im, rev, cost, miss = _day_values(ledger.get(day_key), taxes)
    return {
        "day": day_key,
        "export_kwh": _r(ex, 3),
        "import_kwh": _r(im, 3),
        "revenue": _r(rev, 2),
        "cost": _r(cost, 2),
        "net": _r(rev - cost, 2),
        "slots_missing": miss,
    }


def live_today_money(
    day_record: dict[str, Any] | None, taxes: Taxes
) -> tuple[float, float, float]:
    """(revenue, cost, profit) for a (growing) day from per-slot raw money."""
    _, _, rev, cost, _ = _day_values(day_record, taxes)
    return _r(rev, 2), _r(cost, 2), _r(rev - cost, 2)


def _month_days(year: int, month: int) -> int:
    first = date(year, month, 1)
    nxt = date(year + 1, 1, 1) if month == 12 else date(year, month + 1, 1)
    return (nxt - first).days


def month_report(
    ledger: dict[str, Any],
    month: str,
    taxes: Taxes,
    up_to_day: str | date | int | None = None,
) -> dict[str, Any]:
    """Sum the per-day taxed values of ``month`` ('YYYY-MM').

    ``up_to_day`` (date, 'YYYY-MM-DD' or day number) limits the range to days
    <= it. ``month_days_counted`` is the number of calendar days in range
    (like the legacy report), whether or not they have data.
    """
    year, mon = int(month[:4]), int(month[5:7])
    total_days = _month_days(year, mon)
    end = total_days
    if up_to_day is not None:
        if isinstance(up_to_day, int):
            end = up_to_day
        else:
            d = up_to_day if isinstance(up_to_day, date) else date.fromisoformat(str(up_to_day)[:10])
            if (d.year, d.month) < (year, mon):
                end = 0
            elif (d.year, d.month) == (year, mon):
                end = d.day
        end = max(0, min(end, total_days))

    m_ex = m_im = m_rev = m_cost = 0.0
    for day in range(1, end + 1):
        ex, im, rev, cost, _ = _day_values(
            ledger.get(f"{year:04d}-{mon:02d}-{day:02d}"), taxes
        )
        m_ex += ex
        m_im += im
        m_rev += rev
        m_cost += cost
    return {
        "month": f"{year:04d}-{mon:02d}",
        "month_days_counted": end,
        "month_export_kwh": _r(m_ex, 3),
        "month_import_kwh": _r(m_im, 3),
        "month_revenue": _r(m_rev, 2),
        "month_cost": _r(m_cost, 2),
        "month_net": _r(m_rev - m_cost, 2),
    }


def prune_ledger(
    ledger: dict[str, Any], today_key: str, keep_days: int = 400
) -> dict[str, Any]:
    """Return a deep copy without day records older than ``keep_days``."""
    cutoff = (date.fromisoformat(today_key[:10]) - timedelta(days=keep_days)).isoformat()
    out: dict[str, Any] = {}
    for key, rec in ledger.items():
        try:
            date.fromisoformat(key)
        except (TypeError, ValueError):
            out[key] = copy.deepcopy(rec)
            continue
        if key >= cutoff:
            out[key] = copy.deepcopy(rec)
    return out
