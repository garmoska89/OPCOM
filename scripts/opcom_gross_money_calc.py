#!/usr/bin/env python3
# =============================================================================
#  OPCOM Gross Money  —  daily + monthly report from HA recorder DB
# =============================================================================
#  Usage:
#      python3 opcom_gross_money_calc.py <input.json> [YYYY-MM-DD] [--rebuild-cache]
#          [--charge-extra X] [--charge-tva P] [--discharge-extra X] [--discharge-tva P]
#
#  Extra taxes / TVA (all default 0 = nothing added):
#    Per kWh the effective price becomes (spot + extra_taxes) * (1 + tva/100).
#      --charge-*     -> applied to IMPORTED energy (cost)
#      --discharge-*  -> applied to EXPORTED energy (revenue)
#    extra_taxes is in RON/kWh, tva in %. Example: spot 1.00, extra 0.75,
#    TVA 19 -> (1.00 + 0.75) * 1.19 = 2.0825 RON per kWh.
#    Taxes are applied on top of the RAW cached day totals, so changing them
#    does NOT require a cache rebuild.
#
#  Behaviour:
#    - For a picked day D:
#        * If D == today  -> ALWAYS recompute from recorder (day still growing).
#        * If D <  today  -> use cached totals if present, else compute+cache.
#    - Monthly totals: iterate all days of D's month from the 1st up to
#      min(today, last day of month). For each day: cache lookup.
#      Summed on the fly.
#    - Result JSON: single file with day + month blocks.
#
#  Cache:
#    cache_dir/YYYY-MM-DD.json  ->  {export_kwh, import_kwh, revenue,
#                                    cost, net, slots_missing, version}
#    Version bump forces recompute (see CACHE_VERSION).
#
#  Sign convention (currently HARDCODED in the branches for clarity):
#    +W raw sensor  = consumption (import)  -> cost
#    -W raw sensor  = injection   (export)  -> revenue
#  Flip 'sign_export_positive' in input.json to invert (default: true = no-op).
# =============================================================================

from __future__ import annotations

import json
import os
import sqlite3
import sys
from datetime import datetime, timedelta, timezone, date

try:
    from zoneinfo import ZoneInfo  # Python 3.9+
except ImportError:  # pragma: no cover
    ZoneInfo = None  # type: ignore


CACHE_VERSION = 3  # bump when the calc logic changes -> cache invalidated
#   v2 -> v3 : fixed future-extrapolation bug in time_weighted_mean


# -----------------------------------------------------------------------------
# Config + time helpers
# -----------------------------------------------------------------------------

def load_config(path: str) -> dict:
    with open(path, "r", encoding="utf-8") as fh:
        return json.load(fh)


def parse_day(day_str: str, tz) -> datetime:
    """Return local midnight datetime for the given YYYY-MM-DD in tz."""
    s = str(day_str).strip()[:10]
    d = datetime.strptime(s, "%Y-%m-%d").date()
    return datetime(d.year, d.month, d.day, 0, 0, 0, tzinfo=tz)


def to_utc_ts(dt: datetime) -> float:
    """Convert timezone-aware datetime -> POSIX timestamp (float seconds)."""
    return dt.astimezone(timezone.utc).timestamp()


def month_days(any_day: date) -> list[date]:
    """List of all dates in the same calendar month as any_day."""
    first = any_day.replace(day=1)
    # Find first day of next month, then step back by one day.
    if first.month == 12:
        next_first = first.replace(year=first.year + 1, month=1)
    else:
        next_first = first.replace(month=first.month + 1)
    days = []
    d = first
    while d < next_first:
        days.append(d)
        d += timedelta(days=1)
    return days


# -----------------------------------------------------------------------------
# Recorder DB reader (auto-detects modern vs legacy schema)
# -----------------------------------------------------------------------------

class RecorderReader:
    def __init__(self, db_path: str):
        if not os.path.exists(db_path):
            raise FileNotFoundError(f"Recorder DB not found: {db_path}")
        uri = f"file:{db_path}?mode=ro"
        self.conn = sqlite3.connect(uri, uri=True, timeout=30)
        self.conn.row_factory = sqlite3.Row
        self._detect_schema()

    def _detect_schema(self):
        cur = self.conn.cursor()
        cols = {r[1] for r in cur.execute("PRAGMA table_info(states)")}
        self.has_metadata = "metadata_id" in cols
        self.uses_ts = "last_updated_ts" in cols
        self.ts_expr = "last_updated_ts" if self.uses_ts \
            else "strftime('%s', last_updated)"
        self._meta_cache: dict[str, int | None] = {}
        if self.has_metadata:
            for row in cur.execute(
                "SELECT metadata_id, entity_id FROM states_meta"
            ):
                self._meta_cache[row["entity_id"]] = row["metadata_id"]

    def _entity_filter(self, entity_id: str) -> tuple[str, tuple]:
        if self.has_metadata:
            mid = self._meta_cache.get(entity_id)
            if mid is None:
                return "1=0", ()
            return "metadata_id = ?", (mid,)
        return "entity_id = ?", (entity_id,)

    def get_states_between(
        self, entity_id: str, start_ts: float, end_ts: float,
        include_previous: bool = True,
    ) -> list[tuple[float, float]]:
        where, params = self._entity_filter(entity_id)
        cur = self.conn.cursor()
        rows: list[sqlite3.Row] = []

        if include_previous:
            q_prev = (
                f"SELECT state, {self.ts_expr} AS ts "
                f"FROM states WHERE {where} AND {self.ts_expr} < ? "
                f"ORDER BY {self.ts_expr} DESC LIMIT 1"
            )
            rows.extend(cur.execute(q_prev, params + (start_ts,)).fetchall())

        q = (
            f"SELECT state, {self.ts_expr} AS ts "
            f"FROM states WHERE {where} AND {self.ts_expr} >= ? "
            f"AND {self.ts_expr} < ? ORDER BY {self.ts_expr} ASC"
        )
        rows.extend(cur.execute(q, params + (start_ts, end_ts)).fetchall())

        out: list[tuple[float, float]] = []
        for r in rows:
            s = r["state"]
            if s is None or s in ("unknown", "unavailable", ""):
                continue
            try:
                v = float(s)
            except (ValueError, TypeError):
                continue
            out.append((float(r["ts"]), v))
        out.sort(key=lambda x: x[0])
        return out

    def close(self):
        try:
            self.conn.close()
        except Exception:
            pass


# -----------------------------------------------------------------------------
# Math helpers
# -----------------------------------------------------------------------------

def time_weighted_mean(
    series: list[tuple[float, float]], start_ts: float, end_ts: float,
    stale_after: float = 900.0,
) -> float | None:
    """Time-weighted mean of a stepped signal over [start_ts, end_ts).

    Returns None (=missing slot) if any of these hold:
      - the slot has NO samples inside it AND no sample exists after end_ts
        (=we would be extrapolating the last known value into an unknown
         future, which produces phantom energy)
      - the last sample before start_ts is older than `stale_after` seconds
        AND no sample exists inside the slot (=sensor was offline)
    """
    if end_ts <= start_ts:
        return None

    starting_value: float | None = None
    starting_ts: float | None = None
    inside: list[tuple[float, float]] = []
    has_after: bool = False

    for ts, v in series:
        if ts < start_ts:
            starting_value = v
            starting_ts = ts
        elif ts < end_ts:
            inside.append((ts, v))
        else:
            has_after = True
            break

    # No data at all touching this slot -> missing
    if starting_value is None and not inside:
        return None

    # No samples inside this slot AND no samples after it => we would
    # extrapolate the last known value forward, potentially for many hours.
    # Refuse and mark as missing.
    if not inside and not has_after:
        return None

    # No samples inside this slot AND the last sample before is stale
    # (sensor probably offline). Mark as missing to avoid trusting a
    # frozen reading.
    if (
        not inside
        and starting_ts is not None
        and (start_ts - starting_ts) > stale_after
    ):
        return None

    if starting_value is None:
        starting_value = inside[0][1]

    total_area = 0.0
    current_val = starting_value
    current_ts = start_ts
    for ts, v in inside:
        if ts <= current_ts:
            current_val = v
            continue
        dt = ts - current_ts
        total_area += current_val * dt
        current_ts = ts
        current_val = v
    dt = end_ts - current_ts
    if dt > 0:
        total_area += current_val * dt
    return total_area / (end_ts - start_ts)


def value_at(series: list[tuple[float, float]], ts_at: float) -> float | None:
    last = None
    for ts, v in series:
        if ts <= ts_at:
            last = v
        else:
            break
    return last


# -----------------------------------------------------------------------------
# Compute one day (raw from recorder)
# -----------------------------------------------------------------------------

def compute_day_totals(
    cfg: dict,
    reader: RecorderReader,
    the_day: date,
    tz,
) -> dict:
    """Compute totals for a single local day. Returns dict with day totals."""
    day_start_local = datetime(the_day.year, the_day.month, the_day.day,
                               0, 0, 0, tzinfo=tz)
    day_end_local = day_start_local + timedelta(days=1)
    start_ts = to_utc_ts(day_start_local)
    end_ts = to_utc_ts(day_end_local)

    slot_minutes = int(cfg.get("slot_minutes", 15))
    slot_seconds = slot_minutes * 60
    slots_per_day = int(round(86400 / slot_seconds))
    sign_mul = 1.0 if bool(cfg.get("sign_export_positive", True)) else -1.0

    master_series = reader.get_states_between(
        cfg["master_power_entity"], start_ts, end_ts
    )
    slave_series = reader.get_states_between(
        cfg["slave_power_entity"], start_ts, end_ts
    )
    price_series = reader.get_states_between(
        cfg["price_entity"], start_ts - 86400.0, end_ts
    )

    export_kwh = import_kwh = revenue = cost = 0.0
    slots_missing = 0

    for slot in range(slots_per_day):
        s_start = start_ts + slot * slot_seconds
        s_end = s_start + slot_seconds

        pm = time_weighted_mean(master_series, s_start, s_end)
        ps = time_weighted_mean(slave_series, s_start, s_end)

        if pm is None and ps is None:
            slots_missing += 1
            continue

        p_w = ((pm or 0.0) + (ps or 0.0)) * sign_mul
        energy_kwh = p_w * (slot_minutes / 60.0) / 1000.0
        price_used = value_at(price_series, s_start) or 0.0

        # Sign convention on THIS install:
        #   +energy = consumption (import) -> cost
        #   -energy = injection  (export)  -> revenue
        if energy_kwh > 0:
            import_kwh += energy_kwh
            cost += energy_kwh * price_used
        elif energy_kwh < 0:
            e = -energy_kwh
            export_kwh += e
            revenue += e * price_used

    return {
        "day": the_day.isoformat(),
        "export_kwh": round(export_kwh, 4),
        "import_kwh": round(import_kwh, 4),
        "revenue": round(revenue, 4),
        "cost": round(cost, 4),
        "net": round(revenue - cost, 4),
        "slots_missing": slots_missing,
        "version": CACHE_VERSION,
    }


# -----------------------------------------------------------------------------
# Extra taxes + TVA
# -----------------------------------------------------------------------------

def apply_taxes(money: float, kwh: float, extra: float, tva: float) -> float:
    """(spot*kWh + extra*kWh) * (1 + tva/100); money = sum(kWh * spot)."""
    return (money + extra * kwh) * (1.0 + tva / 100.0)


def parse_tax_args(args: list[str]) -> tuple[dict, list[str]]:
    """Pull --charge-extra/--charge-tva/--discharge-extra/--discharge-tva
    (each followed by a number) out of args. Returns (taxes, remaining_args)."""
    keys = {
        "--charge-extra": "charge_extra", "--charge-tva": "charge_tva",
        "--discharge-extra": "discharge_extra", "--discharge-tva": "discharge_tva",
    }
    taxes = {v: 0.0 for v in keys.values()}
    rest: list[str] = []
    i = 0
    while i < len(args):
        a = args[i]
        if a in keys:
            try:
                taxes[keys[a]] = float(str(args[i + 1]).replace(",", "."))
            except (IndexError, ValueError):
                pass                      # bad/missing value -> keep 0
            i += 2
            continue
        rest.append(a)
        i += 1
    return taxes, rest


# -----------------------------------------------------------------------------
# Cache
# -----------------------------------------------------------------------------

def cache_path(cache_dir: str, the_day: date) -> str:
    return os.path.join(cache_dir, f"{the_day.isoformat()}.json")


def load_cached_day(cache_dir: str, the_day: date) -> dict | None:
    p = cache_path(cache_dir, the_day)
    if not os.path.exists(p):
        return None
    try:
        with open(p, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        if int(data.get("version", 0)) != CACHE_VERSION:
            return None                         # stale -> force recompute
        return data
    except Exception:
        return None


def save_cached_day(cache_dir: str, totals: dict) -> None:
    os.makedirs(cache_dir, exist_ok=True)
    p = cache_path(cache_dir, date.fromisoformat(totals["day"]))
    tmp = p + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(totals, fh, ensure_ascii=False, indent=2)
    os.replace(tmp, p)


def get_day_totals(
    cfg: dict, reader: RecorderReader, the_day: date, today: date, tz,
    cache_dir: str, force_recompute: bool = False,
) -> dict:
    """
    Return totals for the_day. Uses cache for past days (D < today);
    always recomputes for today (D == today).
    Future dates return zeros.
    """
    if the_day > today:
        return {
            "day": the_day.isoformat(),
            "export_kwh": 0.0, "import_kwh": 0.0,
            "revenue": 0.0, "cost": 0.0, "net": 0.0,
            "slots_missing": 0, "version": CACHE_VERSION,
        }

    if not force_recompute and the_day < today:
        cached = load_cached_day(cache_dir, the_day)
        if cached is not None:
            return cached

    totals = compute_day_totals(cfg, reader, the_day, tz)

    # Only cache "sealed" past days. Today is still growing -> do not cache.
    if the_day < today:
        save_cached_day(cache_dir, totals)

    return totals


# -----------------------------------------------------------------------------
# Month aggregation
# -----------------------------------------------------------------------------

def compute_month_totals(
    cfg: dict, reader: RecorderReader, ref_day: date, today: date, tz,
    cache_dir: str, force_recompute: bool = False,
    taxes: dict | None = None,
) -> dict:
    """
    Sum totals across all days of ref_day's calendar month up to
    min(today, last day of month).
    """
    all_days = month_days(ref_day)
    end_day = min(today, all_days[-1])
    counted = [d for d in all_days if d <= end_day]

    taxes = taxes or {}
    m_export = m_import = m_revenue = m_cost = 0.0
    for d in counted:
        t = get_day_totals(cfg, reader, d, today, tz, cache_dir,
                           force_recompute=force_recompute)
        m_export += t["export_kwh"]
        m_import += t["import_kwh"]
        m_revenue += apply_taxes(t["revenue"], t["export_kwh"],
                                 taxes.get("discharge_extra", 0.0),
                                 taxes.get("discharge_tva", 0.0))
        m_cost += apply_taxes(t["cost"], t["import_kwh"],
                              taxes.get("charge_extra", 0.0),
                              taxes.get("charge_tva", 0.0))

    return {
        "month": f"{ref_day.year:04d}-{ref_day.month:02d}",
        "month_days_counted": len(counted),
        "month_export_kwh": round(m_export, 3),
        "month_import_kwh": round(m_import, 3),
        "month_revenue": round(m_revenue, 2),
        "month_cost": round(m_cost, 2),
        "month_net": round(m_revenue - m_cost, 2),
    }


# -----------------------------------------------------------------------------
# Main
# -----------------------------------------------------------------------------

def main(argv: list[str]) -> int:
    args = [a for a in argv[1:] if a is not None]
    if not args:
        print("Usage: opcom_gross_money_calc.py <input.json> [YYYY-MM-DD] "
              "[--rebuild-cache]", file=sys.stderr)
        return 2

    force_rebuild = False
    if "--rebuild-cache" in args:
        force_rebuild = True
        args.remove("--rebuild-cache")

    taxes, args = parse_tax_args(args)

    cfg = load_config(args[0])

    tz_name = cfg.get("timezone", "UTC")
    tz = ZoneInfo(tz_name) if (ZoneInfo and tz_name) else timezone.utc

    today = datetime.now(tz).date()

    if len(args) >= 2 and args[1]:
        day_str = args[1]
    else:
        day_str = today.isoformat()
    picked_day = date.fromisoformat(day_str[:10])

    cache_dir = cfg.get(
        "cache_dir",
        os.path.join(os.path.dirname(os.path.abspath(cfg["output_path"])),
                     "opcom_gross_money_cache"),
    )

    reader = RecorderReader(cfg["db_path"])
    try:
        # ---- Day totals (recompute for today, cache for past) ----
        day_totals = get_day_totals(
            cfg, reader, picked_day, today, tz, cache_dir,
            force_recompute=force_rebuild,
        )

        # ---- Month totals (sum-of-days from month of picked day) ----
        month_totals = compute_month_totals(
            cfg, reader, picked_day, today, tz, cache_dir,
            force_recompute=force_rebuild, taxes=taxes,
        )
    finally:
        reader.close()

    day_revenue = apply_taxes(day_totals["revenue"], day_totals["export_kwh"],
                              taxes["discharge_extra"], taxes["discharge_tva"])
    day_cost = apply_taxes(day_totals["cost"], day_totals["import_kwh"],
                           taxes["charge_extra"], taxes["charge_tva"])

    result = {
        "day": day_totals["day"],
        "export_kwh": round(day_totals["export_kwh"], 3),
        "import_kwh": round(day_totals["import_kwh"], 3),
        "revenue": round(day_revenue, 2),
        "cost": round(day_cost, 2),
        "net": round(day_revenue - day_cost, 2),
        "slots_missing": day_totals["slots_missing"],

        "month": month_totals["month"],
        "month_days_counted": month_totals["month_days_counted"],
        "month_export_kwh": month_totals["month_export_kwh"],
        "month_import_kwh": month_totals["month_import_kwh"],
        "month_revenue": month_totals["month_revenue"],
        "month_cost": month_totals["month_cost"],
        "month_net": month_totals["month_net"],

        "currency": cfg.get("currency", "RON"),
        "generated_at": datetime.now(tz).isoformat(timespec="seconds"),
        "cache_version": CACHE_VERSION,
        "taxes": taxes,
    }

    out_path = cfg["output_path"]
    os.makedirs(os.path.dirname(out_path), exist_ok=True)
    tmp = out_path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(result, fh, ensure_ascii=False, indent=2)
    os.replace(tmp, out_path)

    print(
        f"[opcom_gross_money] day={result['day']} "
        f"D exp={result['export_kwh']} imp={result['import_kwh']} "
        f"rev={result['revenue']} cost={result['cost']} net={result['net']} | "
        f"M({result['month']} n={result['month_days_counted']}) "
        f"exp={result['month_export_kwh']} imp={result['month_import_kwh']} "
        f"rev={result['month_revenue']} cost={result['month_cost']} "
        f"net={result['month_net']} ({result['currency']}) "
        f"cache={cache_dir}"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
