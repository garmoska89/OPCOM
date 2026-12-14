#!/usr/bin/env python3
# Copyright (c) 2026 Serghei Plamadeala. All rights reserved. Contact: +40 757 294 327
"""
OPCOM Battery Schedule Calculator (Charge & Discharge)

Operates on a rolling cycle window (default 14:00 today -> 14:00 tomorrow).
Recalculated periodically (default every 30 min).

Single-slot queue model (2026-11 refactor):
  The optimizer produces the full ORDERED LIST of best windows (each window =
  run of consecutive top-N intervals; gaps split them into separate windows).
  Home Assistant stores this list in sensor.opcom_schedule attributes and
  writes ONLY the earliest-upcoming (or currently active) window to Solis
  slot 1. Slots 2-6 are always kept empty. When the active window ends, HA
  advances to the next window in the queue.

Calculates independently:
  - Discharge: pick most expensive intervals to sell energy
  - Charge: pick cheapest intervals to buy energy from grid

Output JSON -> /config/www/opcom/opcom_battery_schedule.json
"""

import json
import math
import sys
from pathlib import Path

OUTPUT_DIR = Path("/config/www/opcom")
OUTPUT_FILE = OUTPUT_DIR / "opcom_battery_schedule.json"


def interval_to_time(interval: int) -> str:
    """Convert interval index (0-95) to time string HH:MM."""
    minutes = interval * 15
    return f"{minutes // 60:02d}:{minutes % 60:02d}"


def interval_end_time(interval: int) -> str:
    """Convert interval index to its END time."""
    minutes = (interval + 1) * 15
    if minutes >= 1440:
        return "23:59"
    return f"{minutes // 60:02d}:{minutes % 60:02d}"


def time_to_interval(hour: int, minute: int) -> int:
    """Convert hour:minute to interval index (0-95)."""
    return hour * 4 + minute // 15


def group_consecutive(entries: list[dict]) -> list[list[dict]]:
    """Group entries by consecutive sequence numbers."""
    if not entries:
        return []
    groups = [[entries[0]]]
    for i in range(1, len(entries)):
        if entries[i]["seq"] == entries[i - 1]["seq"] + 1:
            groups[-1].append(entries[i])
        else:
            groups.append([entries[i]])
    return groups


def merge_to_n_periods(groups: list[list[dict]], max_periods: int) -> list[list[dict]]:
    """
    Merge groups until we have at most max_periods.
    Strategy: merge adjacent groups with smallest gap.
    """
    while len(groups) > max_periods:
        best_gap_size = float("inf")
        best_idx = 0

        for i in range(len(groups) - 1):
            gap_start_seq = groups[i][-1]["seq"] + 1
            gap_end_seq = groups[i + 1][0]["seq"]
            gap_size = gap_end_seq - gap_start_seq
            if gap_size < best_gap_size:
                best_gap_size = gap_size
                best_idx = i

        gap_start_seq = groups[best_idx][-1]["seq"] + 1
        gap_end_seq = groups[best_idx + 1][0]["seq"]
        gap_entries = []
        for seq in range(gap_start_seq, gap_end_seq):
            gap_entries.append({
                "seq": seq,
                "interval": -1,
                "day": "gap",
                "price": 0,
                "time": "",
                "is_gap": True,
            })
        merged = groups[best_idx] + gap_entries + groups[best_idx + 1]
        groups = groups[:best_idx] + [merged] + groups[best_idx + 2:]

    return groups


def build_price_window(params: dict, price_filter: str = "none",
                       price_threshold: float = 0) -> list[dict]:
    """
    Build a unified price window from now to cycle end.

    price_filter:
      "above" = only include intervals with price >= threshold (for discharge)
      "below" = only include intervals with price <= threshold (for charge)
      "none"  = include all
    """
    today_prices = params.get("today_prices", [])
    tomorrow_prices = params.get("tomorrow_prices", [])
    today_date = params.get("today_date", "")
    tomorrow_date = params.get("tomorrow_date", "")
    cycle_start_hour = params.get("cycle_start_hour", 14)
    cycle_start_minute = params.get("cycle_start_minute", 0)
    now_hour = params.get("now_hour", 0)
    now_minute = params.get("now_minute", 0)

    cycle_start_interval = time_to_interval(cycle_start_hour, cycle_start_minute)
    now_interval = time_to_interval(now_hour, now_minute)

    def price_ok(price: float) -> bool:
        if price_filter == "above":
            return price >= price_threshold
        elif price_filter == "below":
            return price <= price_threshold
        return True

    window = []
    seq = 0

    if now_interval >= cycle_start_interval:
        # First half: today from now to 23:59, then tomorrow 00:00 to cycle_start
        if today_prices and len(today_prices) == 96:
            for i in range(now_interval, 96):
                if price_ok(today_prices[i]):
                    window.append({
                        "seq": seq, "interval": i, "day": "today",
                        "date": today_date, "price": today_prices[i],
                        "time": interval_to_time(i), "is_gap": False,
                    })
                seq += 1

        if tomorrow_prices and len(tomorrow_prices) == 96:
            for i in range(0, cycle_start_interval):
                if price_ok(tomorrow_prices[i]):
                    window.append({
                        "seq": seq, "interval": i, "day": "tomorrow",
                        "date": tomorrow_date, "price": tomorrow_prices[i],
                        "time": interval_to_time(i), "is_gap": False,
                    })
                seq += 1
    else:
        # Second half: today from now to cycle_start
        if today_prices and len(today_prices) == 96:
            for i in range(now_interval, cycle_start_interval):
                if price_ok(today_prices[i]):
                    window.append({
                        "seq": seq, "interval": i, "day": "today",
                        "date": today_date, "price": today_prices[i],
                        "time": interval_to_time(i), "is_gap": False,
                    })
                seq += 1

    return window


def build_periods(groups: list[list[dict]], energy_per_slot: float,
                  total_energy_kwh: float,
                  mode: str = "discharge",
                  extra_taxes: float = 0.0,
                  tva: float = 0.0) -> tuple[list[dict], float, float, list[int]]:
    """
    Build output periods from grouped intervals.
    Returns (periods_list, total_revenue, total_kwh, intervals_used).

    One period per group. No padding to a max_periods count -- the output
    length equals the number of groups. HA stores this as a queue and plays
    through one at a time on Solis slot 1.

    extra_taxes (RON/kWh) and tva (%) only affect the displayed money estimate:
    money per kWh = (price/1000 + extra_taxes) * (1 + tva/100). They never
    influence which intervals are selected (that uses the raw spot price).
    """
    tva_mul = 1.0 + tva / 100.0
    result_periods = []
    total_revenue = 0.0
    total_kwh = 0.0
    all_intervals = []
    remaining_kwh = total_energy_kwh

    for slot_num, group in enumerate(groups, 1):
        real_entries = [e for e in group if not e.get("is_gap", False)]
        all_entries = group

        first_entry = all_entries[0]
        last_entry = all_entries[-1]

        if first_entry["day"] == "gap":
            for e in all_entries:
                if not e.get("is_gap"):
                    first_entry = e
                    break
        if last_entry["day"] == "gap":
            for e in reversed(all_entries):
                if not e.get("is_gap"):
                    last_entry = e
                    break

        start_time = interval_to_time(
            all_entries[0]["interval"] if all_entries[0]["interval"] >= 0
            else first_entry["interval"]
        )
        end_time = interval_end_time(
            all_entries[-1]["interval"] if all_entries[-1]["interval"] >= 0
            else last_entry["interval"]
        )

        days_in_period = set(e["day"] for e in real_entries)
        day_label = "/".join(sorted(days_in_period))

        total_intervals = len(all_entries)
        period_kwh = min(total_intervals * energy_per_slot, remaining_kwh)

        # Revenue/cost calculation
        money = 0.0
        slots_filled = 0
        for e in all_entries:
            if slots_filled * energy_per_slot >= remaining_kwh:
                break
            slot_energy = min(energy_per_slot, remaining_kwh - slots_filled * energy_per_slot)
            if not e.get("is_gap", False):
                money += slot_energy * (e["price"] / 1000.0 + extra_taxes) * tva_mul
            slots_filled += 1

        avg_price = (sum(e["price"] for e in real_entries) / len(real_entries)) if real_entries else 0

        result_periods.append({
            "slot": slot_num,
            "start": start_time,
            "end": end_time,
            "day": day_label,
            "intervals": total_intervals,
            "real_intervals": len(real_entries),
            "gap_intervals": total_intervals - len(real_entries),
            "kwh": round(period_kwh, 2),
            "avg_price": round(avg_price, 2),
            "money_lei": round(money, 2),
            "enabled": True,
        })
        total_revenue += money
        total_kwh += period_kwh
        remaining_kwh -= period_kwh
        all_intervals.extend([e["interval"] for e in real_entries])

    # No padding -- queue length == groups length. Downstream HA only writes
    # the next-upcoming window to Solis slot 1 and ensures slots 2-6 stay empty.

    return result_periods, total_revenue, total_kwh, all_intervals


def calculate_discharge(params: dict) -> dict:
    """Calculate optimal discharge windows (queue).

    Single SoC parameter (min_soc) is both the floor and the start threshold:
    discharge is planned only when current_soc > min_soc (usable energy > 0).

    Produces the full ORDERED queue of windows. Each window is a run of
    consecutive top-N-priced intervals; price gaps split them into separate
    windows. The queue is NOT capped at any max_periods count -- Home Assistant
    plays through them one at a time on Solis slot 1.

    Note: during active discharge we still compute the queue (the active-slot
    detection and the "which window is next" decision live in HA, not here).
    """
    current_soc = params["current_soc"]
    min_soc = params["min_soc"]
    capacity_ah = params["capacity_ah"]
    voltage = params["battery_voltage"]
    max_discharge_a = params["max_discharge_a"]

    if current_soc <= min_soc:
        return {"status": "skip", "message": f"SoC {current_soc}% <= min {min_soc}%",
                "periods": []}

    usable_ah = (current_soc - min_soc) / 100.0 * capacity_ah
    usable_kwh = usable_ah * voltage / 1000.0
    max_power_kw = max_discharge_a * voltage / 1000.0
    energy_per_slot = max_power_kw * 0.25

    if energy_per_slot <= 0:
        return {"status": "error", "message": "Discharge energy per slot is zero",
                "periods": []}

    slots_needed = math.ceil(usable_kwh / energy_per_slot)
    min_price = params.get("min_price", 0)

    window = build_price_window(params, "above", min_price)
    if not window:
        return {"status": "skip", "message": "No discharge intervals available",
                "periods": []}

    by_price = sorted(window, key=lambda x: x["price"], reverse=True)
    selected = by_price[:slots_needed]
    if not selected:
        return {"status": "skip", "message": "No discharge intervals selected",
                "periods": []}

    selected.sort(key=lambda x: x["seq"])
    groups = group_consecutive(selected)
    # NO merge_to_n_periods -- all natural gap-split groups become separate
    # windows in the queue. HA plays them one at a time on Solis slot 1.

    periods, revenue, kwh, intervals = build_periods(
        groups, energy_per_slot, usable_kwh, "discharge",
        extra_taxes=params.get("discharge_extra_taxes", 0.0),
        tva=params.get("discharge_tva", 0.0),
    )

    period_msgs = []
    for p in periods:
        period_msgs.append(
            f"W{p['slot']}: {p['start']}-{p['end']} ({p['day']}, "
            f"{p['real_intervals']} slots, ~{p['money_lei']:.1f} lei)"
        )

    slots_scheduled = len(intervals)

    return {
        "status": "ok",
        "usable_kwh": round(usable_kwh, 2),
        "usable_ah": round(usable_ah, 1),
        "slots_needed": slots_needed,
        "slots_scheduled": slots_scheduled,
        "max_power_kw": round(max_power_kw, 2),
        "energy_per_slot_kwh": round(energy_per_slot, 2),
        "window_intervals": len(window),
        "windows_count": len(periods),
        "periods": periods,
        "total_revenue_lei": round(revenue, 2),
        "total_kwh": round(kwh, 2),
        "intervals_used": intervals,
        "message": " | ".join(period_msgs) if period_msgs else "No discharge windows",
    }


def calculate_charge(params: dict) -> dict:
    """Calculate optimal charge windows (queue).

    Mirror of calculate_discharge: produces the full ordered queue of windows
    (cheapest-price blocks of consecutive intervals). HA plays them one at a
    time on Solis charge slot 1.
    """
    current_soc = params["current_soc"]
    target_soc = params.get("charge_target_soc", 80)
    capacity_ah = params["capacity_ah"]
    voltage = params["battery_voltage"]
    max_charge_a = params.get("max_charge_current_a", 100)
    max_price = params.get("max_charge_price", 500)

    if current_soc >= target_soc:
        return {"status": "skip", "message": f"SoC {current_soc}% >= target {target_soc}%",
                "periods": []}

    needed_ah = (target_soc - current_soc) / 100.0 * capacity_ah
    needed_kwh = needed_ah * voltage / 1000.0
    max_power_kw = max_charge_a * voltage / 1000.0
    energy_per_slot = max_power_kw * 0.25

    if energy_per_slot <= 0:
        return {"status": "error", "message": "Charge energy per slot is zero",
                "periods": []}

    slots_needed = math.ceil(needed_kwh / energy_per_slot)

    window = build_price_window(params, "below", max_price)
    if not window:
        return {"status": "skip",
                "message": "No charge intervals available (all above max price)",
                "periods": []}

    # Sort by price ASCENDING (cheapest first)
    by_price = sorted(window, key=lambda x: x["price"])
    selected = by_price[:slots_needed]
    if not selected:
        return {"status": "skip", "message": "No charge intervals selected",
                "periods": []}

    selected.sort(key=lambda x: x["seq"])
    groups = group_consecutive(selected)
    # NO merge_to_n_periods -- same as discharge, keep natural gap-split windows.

    periods, cost, kwh, intervals = build_periods(
        groups, energy_per_slot, needed_kwh, "charge",
        extra_taxes=params.get("charge_extra_taxes", 0.0),
        tva=params.get("charge_tva", 0.0),
    )

    period_msgs = []
    for p in periods:
        period_msgs.append(
            f"W{p['slot']}: {p['start']}-{p['end']} ({p['day']}, "
            f"{p['real_intervals']} slots, ~{p['money_lei']:.1f} lei)"
        )

    slots_scheduled = len(intervals)

    return {
        "status": "ok",
        "needed_kwh": round(needed_kwh, 2),
        "needed_ah": round(needed_ah, 1),
        "target_soc": target_soc,
        "slots_needed": slots_needed,
        "slots_scheduled": slots_scheduled,
        "max_power_kw": round(max_power_kw, 2),
        "energy_per_slot_kwh": round(energy_per_slot, 2),
        "window_intervals": len(window),
        "windows_count": len(periods),
        "periods": periods,
        "total_cost_lei": round(cost, 2),
        "total_kwh": round(kwh, 2),
        "intervals_used": intervals,
        "message": " | ".join(period_msgs) if period_msgs else "No charge windows",
    }


def clear_side(side: str) -> int:
    """Surgically blank one side (charge or discharge) in the output JSON.

    Called by HA when the user turns Auto Charge/Discharge OFF, to make the
    P1..Pn windows disappear from the dashboard immediately without running
    a full optimizer pass (which would be wasted work since the user just
    said "don't run this side").

    - Loads the existing /config/www/opcom/opcom_battery_schedule.json.
    - Replaces the targeted side with the same "disabled" shape the main
      calc writes when the auto-boolean is off: {"status":"disabled",
      "message":"Auto <side> is off"}.
    - Leaves the OTHER side's "periods" intact so its queue stays visible.
    - If the file is missing / unreadable, writes a minimal stub with BOTH
      sides empty (safe fallback).

    Exit codes: 0 ok, 1 on bad arg.
    """
    if side not in ("charge", "discharge"):
        print(json.dumps({"status": "error",
                          "message": f"--clear-side expects 'charge' or 'discharge', got '{side}'"}))
        return 1

    disabled_block = {"status": "disabled", "message": f"Auto {side} is off"}

    # Try to preserve the untouched side. Fall back to a fresh stub on any error.
    try:
        current = json.loads(OUTPUT_FILE.read_text("utf-8"))
    except (OSError, json.JSONDecodeError):
        current = {
            "timestamp": "",
            "cycle": "",
            "current_soc": 0,
            "battery_voltage": 48,
            "discharge": {},
            "charge": {},
        }

    current[side] = disabled_block

    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    OUTPUT_FILE.write_text(json.dumps(current, indent=2, ensure_ascii=False), "utf-8")

    print(json.dumps({"status": "ok", "message": f"Cleared {side} side"}, ensure_ascii=False))
    return 0


def main() -> int:
    if len(sys.argv) < 2:
        print(json.dumps({"status": "error", "message": "Usage: script.py <input.json> OR script.py --clear-side <charge|discharge>"}))
        return 1

    # Lightweight branch: HA calls this when the user flips an auto toggle OFF
    # to blank one side of the schedule JSON without running the full optimizer.
    if sys.argv[1] == "--clear-side":
        if len(sys.argv) < 3:
            print(json.dumps({"status": "error", "message": "--clear-side requires an argument: charge or discharge"}))
            return 1
        return clear_side(sys.argv[2])

    input_file = Path(sys.argv[1])
    if not input_file.exists():
        print(json.dumps({"status": "error", "message": f"Input file not found: {input_file}"}))
        return 1

    try:
        params = json.loads(input_file.read_text("utf-8"))
    except (json.JSONDecodeError, OSError) as e:
        print(json.dumps({"status": "error", "message": f"Failed to read input: {e}"}))
        return 1

    now_hour = params.get("now_hour", 0)
    now_minute = params.get("now_minute", 0)
    cycle_start_hour = params.get("cycle_start_hour", 14)
    cycle_start_minute = params.get("cycle_start_minute", 0)

    # Calculate discharge
    auto_discharge = params.get("auto_discharge", True)
    discharge = calculate_discharge(params) if auto_discharge else {
        "status": "disabled", "message": "Auto discharge is off"
    }

    # Calculate charge
    auto_charge = params.get("auto_charge", False)
    charge = calculate_charge(params) if auto_charge else {
        "status": "disabled", "message": "Auto charge is off"
    }

    result = {
        "timestamp": f"{now_hour:02d}:{now_minute:02d}",
        "cycle": f"{cycle_start_hour:02d}:{cycle_start_minute:02d} to {cycle_start_hour:02d}:{cycle_start_minute:02d}",
        "current_soc": params.get("current_soc", 0),
        "battery_voltage": params.get("battery_voltage", 48),
        "discharge": discharge,
        "charge": charge,
    }

    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    OUTPUT_FILE.write_text(json.dumps(result, indent=2, ensure_ascii=False), "utf-8")

    print(json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
