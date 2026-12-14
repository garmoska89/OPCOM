"""Tests for the pure optimizer (no Home Assistant needed).

Default battery in ``mk()``: 100 Ah @ 50 V = 5 kWh, 20 A -> 1 kW -> 0.25 kWh per
slot. SoC 60 with min 20 -> 2.0 kWh usable -> 8 slots; SoC 40 -> 1.0 kWh -> 4
slots. Charge 60 -> 80 -> 1.0 kWh -> 4 slots.
"""

from __future__ import annotations

import importlib.util
import random
from datetime import date, datetime, time
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from custom_components.opcom.optimizer import (
    Params,
    Slot,
    build_window,
    calculate_charge,
    calculate_discharge,
    clear_side_result,
    compute_schedule,
    day_slot_count,
)

TZ = ZoneInfo("Europe/Bucharest")
D = date(2026, 6, 10)  # normal 96-slot day
CYCLE = time(14, 0)


def dt(h: int, m: int = 0, d: date = D) -> datetime:
    return datetime(d.year, d.month, d.day, h, m, tzinfo=TZ)


def flat(value: float = 100.0, n: int = 96) -> list[float]:
    return [value] * n


def prices_with(base: float, overrides: dict[int, float], n: int = 96) -> list[float]:
    p = [base] * n
    for i, v in overrides.items():
        p[i] = v
    return p


def mk(**kw) -> Params:
    base = dict(
        current_soc=60.0,
        capacity_ah=100.0,
        battery_voltage=50.0,
        min_soc=20.0,
        max_discharge_a=20.0,
        min_price=0.0,
        charge_target_soc=80.0,
        max_charge_current_a=20.0,
        max_charge_price=1000.0,
    )
    base.update(kw)
    return Params(**base)


def dis(today, tomorrow, now, p, cycle=CYCLE):
    return calculate_discharge(build_window(today, tomorrow, now, cycle, TZ, "above", p.min_price), p)


def chg(today, tomorrow, now, p, cycle=CYCLE):
    return calculate_charge(
        build_window(today, tomorrow, now, cycle, TZ, "below", p.max_charge_price), p
    )


# ------------------------------------------------------------------ skip / error


def test_discharge_skip_when_soc_at_or_below_min():
    r = dis(flat(), [], dt(15), mk(current_soc=20.0))
    assert r == {"status": "skip", "message": "SoC 20.0% <= min 20.0%", "periods": []}


def test_charge_skip_when_soc_at_or_above_target():
    r = chg(flat(), [], dt(15), mk(current_soc=80.0))
    assert r == {"status": "skip", "message": "SoC 80.0% >= target 80.0%", "periods": []}


def test_zero_energy_per_slot_is_error():
    r = dis(flat(), [], dt(15), mk(max_discharge_a=0))
    assert r["status"] == "error" and r["message"] == "Discharge energy per slot is zero"
    r = chg(flat(), [], dt(15), mk(max_charge_current_a=0))
    assert r["status"] == "error" and r["message"] == "Charge energy per slot is zero"


def test_unavailable_soc_or_voltage_is_skip():
    """Deliberate fix c: no guessing 0 / 48."""
    exp = {"status": "skip", "message": "SoC or battery voltage unavailable", "periods": []}
    w = build_window(flat(), [], dt(15), CYCLE, TZ)
    for kw in ({"current_soc": None}, {"battery_voltage": None}):
        assert calculate_discharge(w, mk(**kw)) == exp
        assert calculate_charge(w, mk(**kw)) == exp
    s = compute_schedule(flat(), [], dt(15), CYCLE, TZ, mk(current_soc=None, auto_charge=True))
    assert s["discharge"] == exp and s["charge"] == exp
    assert s["current_soc"] is None


def test_no_intervals_above_min_price():
    p = mk(min_price=500)
    assert build_window(flat(100), [], dt(15), CYCLE, TZ, "above", 500) == []
    r = dis(flat(100), [], dt(15), p)
    assert r == {"status": "skip", "message": "No discharge intervals available", "periods": []}


def test_no_intervals_below_max_charge_price():
    r = chg(flat(900), [], dt(15), mk(max_charge_price=500))
    assert r["status"] == "skip"
    assert r["message"] == "No charge intervals available (all above max price)"
    assert r["periods"] == []


# ------------------------------------------------------------- selection


def test_discharge_picks_top_n_prices():
    today = prices_with(100, {64: 900, 65: 901, 66: 902, 67: 903, 70: 899})  # 16:00-17:00, 17:30
    tomorrow = prices_with(100, {8: 800, 9: 801, 10: 802, 11: 803})  # 02:00-03:00
    r = dis(today, tomorrow, dt(15), mk())  # needs 8 slots
    assert r["status"] == "ok"
    assert r["usable_kwh"] == 2.0 and r["usable_ah"] == 40.0
    assert r["slots_needed"] == 8 and r["slots_scheduled"] == 8
    assert r["max_power_kw"] == 1.0 and r["energy_per_slot_kwh"] == 0.25
    # 5 today-highs (incl. 899 @17:30) + 3 best of the tomorrow block (803, 802, 801)
    starts = [(q["start"], q["end"], q["day"]) for q in r["periods"]]
    assert starts == [
        ("16:00", "17:00", "today"),
        ("17:30", "17:45", "today"),
        ("02:15", "03:00", "tomorrow"),
    ]
    assert r["windows_count"] == 3
    assert r["intervals_used"] == [64, 65, 66, 67, 70, 9, 10, 11]
    assert r["total_kwh"] == 2.0
    assert r["message"].startswith("W1: 16:00-17:00 (today, 4 slots, ~")


def test_charge_picks_cheapest_n():
    today = prices_with(300, {60: 10, 61: 20, 62: 30, 63: 40, 80: 5})
    r = chg(today, [], dt(10), mk(), cycle=time(23, 0))
    assert r["status"] == "ok"
    assert r["needed_kwh"] == 1.0 and r["needed_ah"] == 20.0 and r["target_soc"] == 80.0
    assert r["slots_needed"] == 4
    # cheapest 4: 5 (20:00), 10, 20, 30 (15:00..15:30)
    assert [(q["start"], q["end"]) for q in r["periods"]] == [("15:00", "15:45"), ("20:00", "20:15")]
    assert r["intervals_used"] == [60, 61, 62, 80]
    assert r["total_cost_lei"] == round(0.25 * (10 + 20 + 30 + 5) / 1000, 2)


def test_ties_resolved_by_window_order():
    # all equal prices: first N slots of the window win (stable)
    r = dis(flat(500), [], dt(15), mk(current_soc=40.0))
    assert r["intervals_used"] == [60, 61, 62, 63]
    r = chg(flat(50), [], dt(15), mk())
    assert r["intervals_used"] == [60, 61, 62, 63]


def test_gap_splits_windows_even_when_filtered_slot_between():
    # high at 64,65 and 67,68; slot 66 filtered by threshold -> seq gap -> 2 windows
    today = prices_with(100, {64: 600, 65: 600, 67: 600, 68: 600})
    p = mk(current_soc=40.0, min_price=500)
    r = dis(today, [], dt(15), p)
    assert r["window_intervals"] == 4
    assert [(q["start"], q["end"], q["real_intervals"], q["gap_intervals"]) for q in r["periods"]] == [
        ("16:00", "16:30", 2, 0),
        ("16:45", "17:15", 2, 0),
    ]
    assert [q["slot"] for q in r["periods"]] == [1, 2]


def test_threshold_filtering_limits_slots():
    today = prices_with(100, {64: 600, 65: 700, 66: 550})
    r = dis(today, [], dt(15), mk(min_price=500))  # wants 8 slots, only 3 qualify
    assert r["slots_needed"] == 8
    assert r["slots_scheduled"] == 3
    assert r["window_intervals"] == 3
    assert r["total_kwh"] == 0.75
    # boundary is inclusive for discharge (>=) and charge (<=)
    today = prices_with(100, {64: 500})
    assert dis(today, [], dt(15), mk(min_price=500))["slots_scheduled"] == 1
    assert chg(flat(500), [], dt(15), mk(max_charge_price=500))["status"] == "ok"
    assert chg(flat(500.01), [], dt(15), mk(max_charge_price=500))["status"] == "skip"


def test_negative_prices_charge():
    today = prices_with(100, {64: -50, 65: -40, 66: -30, 67: -20})
    r = chg(today, [], dt(15), mk(max_charge_price=0))
    assert r["intervals_used"] == [64, 65, 66, 67]
    assert r["periods"][0]["avg_price"] == -35.0
    assert r["total_cost_lei"] == pytest.approx(-0.03, abs=0.011)


def test_partial_last_slot_kwh():
    # soc 41 -> 21 Ah * 50 V = 1.05 kWh -> 5 slots, last one holds only 0.05 kWh
    today = prices_with(100, {64: 400, 65: 400, 66: 400, 67: 400, 68: 400})
    r = dis(today, [], dt(15), mk(current_soc=41.0))
    assert r["usable_kwh"] == 1.05 and r["slots_needed"] == 5
    assert len(r["periods"]) == 1
    q = r["periods"][0]
    assert q["intervals"] == 5 and q["kwh"] == 1.05
    assert q["money_lei"] == round(1.05 * 0.4, 2)  # 0.42
    assert r["total_kwh"] == 1.05


# ------------------------------------------------------------- window / cycle


def test_window_after_cycle_start_includes_tomorrow():
    # now 12:20 (slot 12:15) with cycle 09:00 -> today 12:15.., tomorrow before 09:00
    w = build_window(flat(), flat(), dt(12, 20), time(9, 0), TZ)
    assert w[0].start == dt(12, 15) and w[0].day == "today" and w[0].seq == 0
    assert len([s for s in w if s.day == "today"]) == 96 - 49
    tom = [s for s in w if s.day == "tomorrow"]
    assert len(tom) == 36
    assert tom[0].start.hour == 0 and tom[-1].start == dt(8, 45, date(2026, 6, 11))
    # seq adjacency across midnight
    assert w[46].seq == 46 and w[46].start == dt(23, 45) and w[47].seq == 47
    assert w[47].start == dt(0, 0, date(2026, 6, 11))
    assert [s.seq for s in w] == list(range(len(w)))


def test_window_before_cycle_start_only_today_up_to_cycle():
    # now 12:20 with cycle 14:00 -> 12:15 .. 13:45 today only (7 slots)
    w = build_window(flat(), flat(), dt(12, 20), time(14, 0), TZ)
    assert len(w) == 7
    assert w[0].start == dt(12, 15) and w[-1].start == dt(13, 45)
    assert {s.day for s in w} == {"today"}


def test_window_now_equals_cycle_start_goes_to_next_day():
    w = build_window(flat(), flat(), dt(14, 0), time(14, 0), TZ)
    assert len(w) == 40 + 56  # 14:00..23:45 today + 00:00..13:45 tomorrow
    assert w[0].start == dt(14, 0)


def test_window_includes_currently_running_slot():
    w = build_window(flat(), [], dt(12, 14), time(14, 0), TZ)
    assert w[0].start == dt(12, 0)
    w = build_window(flat(), [], dt(12, 15), time(14, 0), TZ)
    assert w[0].start == dt(12, 15)


def test_window_without_tomorrow_prices():
    w = build_window(flat(), [], dt(15), CYCLE, TZ)
    assert len(w) == 96 - 60 and {s.day for s in w} == {"today"}
    w = build_window(flat(), None, dt(15), CYCLE, TZ)
    assert len(w) == 96 - 60


def test_window_ignores_wrong_length_lists():
    assert build_window(flat(n=95), [], dt(15), CYCLE, TZ) == []
    w = build_window(flat(), flat(n=97), dt(15), CYCLE, TZ)
    assert {s.day for s in w} == {"today"}


def test_window_filter_modes():
    today = prices_with(100, {64: 600})
    assert [s.seq for s in build_window(today, [], dt(15), CYCLE, TZ, "above", 500)] == [4]
    assert len(build_window(today, [], dt(15), CYCLE, TZ, "below", 500)) == 35
    assert len(build_window(today, [], dt(15), CYCLE, TZ, "none", 0)) == 36


def test_slot_is_frozen_dataclass():
    s = Slot(0, dt(1), "today", 1.0)
    with pytest.raises(Exception):
        s.price = 2.0  # type: ignore[misc]


# ------------------------------------------------------------------- taxes


def _one_kwh_slots(price=500.0):
    # soc 40 -> 1.0 kWh -> 4 slots at 16:00..17:00
    return prices_with(100, {64: price, 65: price, 66: price, 67: price})


@pytest.mark.parametrize(
    "extra,tva,money",
    [(0.0, 0.0, 0.50), (0.75, 0.0, 1.25), (0.75, 19.0, 1.49), (0.2, 19.0, 0.83)],
)
def test_discharge_tax_math(extra, tva, money):
    p = mk(current_soc=40.0, discharge_extra_taxes=extra, discharge_tva=tva)
    r = dis(_one_kwh_slots(), [], dt(15), p)
    assert r["periods"][0]["money_lei"] == money
    assert r["total_revenue_lei"] == money
    # avg price stays the RAW spot price
    assert r["periods"][0]["avg_price"] == 500.0


def test_charge_tax_math_uses_charge_inputs_only():
    today = prices_with(900, {64: 500, 65: 500, 66: 500, 67: 500})
    p = mk(charge_extra_taxes=0.75, charge_tva=19.0, discharge_extra_taxes=9.0, discharge_tva=99.0)
    r = chg(today, [], dt(15), p)
    assert r["total_cost_lei"] == 1.49
    assert r["periods"][0]["avg_price"] == 500.0
    p2 = mk(charge_extra_taxes=0.75, charge_tva=19.0)
    assert r["total_cost_lei"] == chg(today, [], dt(15), p2)["total_cost_lei"]


def test_taxes_do_not_change_selection_or_thresholds():
    rnd = random.Random(7)
    today = [rnd.uniform(50, 900) for _ in range(96)]
    base = dis(today, today, dt(15), mk(min_price=300))
    taxed = dis(today, today, dt(15), mk(min_price=300, discharge_extra_taxes=5.0, discharge_tva=100.0))
    assert base["intervals_used"] == taxed["intervals_used"]
    assert [(q["start"], q["end"], q["avg_price"]) for q in base["periods"]] == [
        (q["start"], q["end"], q["avg_price"]) for q in taxed["periods"]
    ]
    assert taxed["total_revenue_lei"] > base["total_revenue_lei"]
    # thresholds compare raw spot: 100 < 150 stays excluded however large the taxes
    r = dis(flat(100), [], dt(15), mk(min_price=150, discharge_extra_taxes=99.0, discharge_tva=99.0))
    assert r["status"] == "skip"
    cb = chg(today, [], dt(15), mk(max_charge_price=200))
    ct = chg(today, [], dt(15), mk(max_charge_price=200, charge_extra_taxes=5.0, charge_tva=100.0))
    assert cb["intervals_used"] == ct["intervals_used"]


# ----------------------------------------------------------------- midnight


def test_midnight_window_is_split_in_two_periods():
    """Deliberate fix b: legacy produced start > end; we split at 00:00."""
    today = prices_with(100, {92: 900, 93: 900, 94: 900, 95: 900})  # 23:00-24:00
    tomorrow = prices_with(100, {0: 900, 1: 900, 2: 900, 3: 900})  # 00:00-01:00
    r = dis(today, tomorrow, dt(22), mk())  # 8 slots
    assert r["slots_scheduled"] == 8
    assert [(q["start"], q["end"], q["day"], q["kwh"]) for q in r["periods"]] == [
        ("23:00", "23:59", "today", 1.0),
        ("00:00", "01:00", "tomorrow", 1.0),
    ]
    for q in r["periods"]:
        assert q["start"] < q["end"]
    assert [q["slot"] for q in r["periods"]] == [1, 2]
    assert r["windows_count"] == 2
    assert r["intervals_used"] == [92, 93, 94, 95, 0, 1, 2, 3]
    assert r["total_kwh"] == 2.0


def test_midnight_split_money_and_partial_energy():
    today = prices_with(100, {94: 500, 95: 500})
    tomorrow = prices_with(100, {0: 500, 1: 500, 2: 500})
    p = mk(current_soc=41.0)  # 1.05 kWh over 5 slots, last holds 0.05 kWh
    r = dis(today, tomorrow, dt(22), p)
    a, b = r["periods"]
    assert (a["start"], a["end"]) == ("23:30", "23:59")
    assert (b["start"], b["end"]) == ("00:00", "00:45")
    assert a["kwh"] == 0.5 and b["kwh"] == 0.55
    assert a["money_lei"] == 0.25 and b["money_lei"] == round(0.55 * 0.5, 2)


# ---------------------------------------------------------------------- DST


def test_day_slot_counts():
    assert day_slot_count(date(2026, 6, 10), TZ) == 96
    assert day_slot_count(date(2026, 10, 25), TZ) == 100
    assert day_slot_count(date(2026, 3, 29), TZ) == 92
    assert day_slot_count(date(2026, 3, 29), "Europe/Bucharest") == 92


def test_fall_back_day_100_slots():
    """Deliberate fix a: 100-slot day is accepted; wall clock repeats 03:00-04:00."""
    d = date(2026, 10, 25)
    w = build_window(flat(n=100), [], dt(0, 0, d), CYCLE, TZ)
    assert len(w) == 60  # 00:00..14:00 local = 15 real hours
    assert w[-1].start == dt(13, 45, d)
    assert w[0].start.utcoffset() != w[-1].start.utcoffset()
    # idx 14..17 = 03:30,03:45 (EEST) then 03:00,03:15 (EET)
    today = prices_with(100, {14: 900, 15: 900, 16: 900, 17: 900}, n=100)
    r = dis(today, [], dt(0, 0, d), mk(current_soc=40.0))
    assert r["status"] == "ok"
    assert r["intervals_used"] == [14, 15, 16, 17]
    # split where the wall clock goes back, so start < end holds
    assert [(q["start"], q["end"]) for q in r["periods"]] == [("03:30", "04:00"), ("03:00", "03:30")]


def test_fall_back_day_with_96_prices_is_invalid():
    d = date(2026, 10, 25)
    assert build_window(flat(n=96), [], dt(0, 0, d), CYCLE, TZ) == []


def test_fall_back_tomorrow_included():
    d = date(2026, 10, 24)
    w = build_window(flat(), flat(n=100), dt(22, 0, d), CYCLE, TZ)
    assert len(w) == 8 + 60
    assert [s.day for s in w].count("tomorrow") == 60


def test_spring_forward_day_92_slots():
    d = date(2026, 3, 29)
    w = build_window(flat(n=92), [], dt(0, 0, d), CYCLE, TZ)
    assert len(w) == 52  # 00:00..14:00 local = 13 real hours
    assert w[-1].start == dt(13, 45, d)
    # idx 10..13 = 02:30, 02:45 (EET) then 04:00, 04:15 (EEST) - the 03:xx hour does not exist
    today = prices_with(100, {10: 900, 11: 900, 12: 900, 13: 900}, n=92)
    r = dis(today, [], dt(0, 0, d), mk(current_soc=40.0))
    assert r["intervals_used"] == [10, 11, 12, 13]
    assert [(q["start"], q["end"]) for q in r["periods"]] == [("02:30", "04:30")]
    # the last slot of the day: index 91 is 23:45
    assert build_window(flat(n=92), [], dt(23, 50, d), time(23, 55), TZ)[0].start == dt(23, 45, d)


def test_spring_forward_tomorrow_in_cycle():
    d = date(2026, 3, 28)
    w = build_window(flat(), flat(n=92), dt(20, 0, d), CYCLE, TZ)
    # 20:00..23:45 today = 16 slots; 00:00..14:00 local on 29th = 52 slots
    assert len(w) == 16 + 52


# --------------------------------------------------------- top-level schedule


def test_compute_schedule_structure_and_cycle_string():
    s = compute_schedule(flat(), flat(), dt(12, 20), time(9, 0), TZ, mk(auto_charge=True))
    assert list(s) == ["timestamp", "cycle", "current_soc", "battery_voltage", "discharge", "charge"]
    assert s["timestamp"] == "12:20"
    assert s["cycle"] == "09:00 to 09:00 (+1d)"
    assert s["current_soc"] == 60.0 and s["battery_voltage"] == 50.0
    assert s["discharge"]["status"] == "ok" and s["charge"]["status"] == "ok"
    for key in (
        "usable_kwh", "usable_ah", "slots_needed", "slots_scheduled", "max_power_kw",
        "energy_per_slot_kwh", "window_intervals", "windows_count", "periods",
        "total_revenue_lei", "total_kwh", "intervals_used", "message",
    ):
        assert key in s["discharge"]
    for key in ("needed_kwh", "needed_ah", "target_soc", "total_cost_lei"):
        assert key in s["charge"]
    assert set(s["discharge"]["periods"][0]) == {
        "slot", "start", "end", "day", "intervals", "real_intervals",
        "gap_intervals", "kwh", "avg_price", "money_lei", "enabled",
    }


def test_compute_schedule_disabled_sides():
    s = compute_schedule(flat(), [], dt(15), CYCLE, TZ, mk(auto_discharge=False, auto_charge=False))
    assert s["discharge"] == {"status": "disabled", "message": "Auto discharge is off", "periods": []}
    assert s["charge"] == {"status": "disabled", "message": "Auto charge is off", "periods": []}
    assert clear_side_result("charge") == s["charge"]
    assert clear_side_result("discharge") == s["discharge"]


def test_compute_schedule_naive_now_is_taken_as_market_time():
    s = compute_schedule(flat(), [], datetime(2026, 6, 10, 15, 5), CYCLE, TZ, mk())
    assert s["timestamp"] == "15:05"


def test_compute_schedule_uses_threshold_for_each_side():
    today = prices_with(100, {64: 900})
    p = mk(auto_charge=True, min_price=500, max_charge_price=150)
    s = compute_schedule(today, [], dt(15), CYCLE, TZ, p)
    assert s["discharge"]["window_intervals"] == 1
    assert s["charge"]["window_intervals"] == 35  # all except the 900 slot


# ------------------------------------------------------------ legacy parity


def _legacy():
    path = Path(__file__).resolve().parents[1] / "scripts" / "opcom_battery_calc.py"
    spec = importlib.util.spec_from_file_location("legacy_opcom_calc", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _legacy_params(today, tomorrow, now, cycle, p: Params) -> dict:
    return {
        "today_prices": today,
        "tomorrow_prices": tomorrow,
        "today_date": "2026-06-10",
        "tomorrow_date": "2026-06-11",
        "cycle_start_hour": cycle.hour,
        "cycle_start_minute": cycle.minute,
        "now_hour": now.hour,
        "now_minute": now.minute,
        "current_soc": p.current_soc,
        "capacity_ah": p.capacity_ah,
        "battery_voltage": p.battery_voltage,
        "min_soc": p.min_soc,
        "max_discharge_a": p.max_discharge_a,
        "min_price": p.min_price,
        "charge_target_soc": p.charge_target_soc,
        "max_charge_current_a": p.max_charge_current_a,
        "max_charge_price": p.max_charge_price,
        "discharge_extra_taxes": p.discharge_extra_taxes,
        "discharge_tva": p.discharge_tva,
        "charge_extra_taxes": p.charge_extra_taxes,
        "charge_tva": p.charge_tva,
    }


@pytest.mark.parametrize("seed", range(12))
@pytest.mark.parametrize("now,cycle", [(dt(15), time(14, 0)), (dt(12, 20), time(9, 0)), (dt(8, 40), time(14, 0))])
def test_parity_with_legacy_on_normal_day(seed, now, cycle):
    legacy = _legacy()
    rnd = random.Random(seed)
    today = [round(rnd.uniform(20, 900), 2) for _ in range(96)]
    tomorrow = [round(rnd.uniform(20, 900), 2) for _ in range(96)]
    p = mk(
        current_soc=rnd.choice([30.0, 45.5, 60.0, 77.0]),
        min_price=rnd.choice([0.0, 300.0]),
        max_charge_price=rnd.choice([400.0, 900.0]),
        charge_target_soc=90.0,
        discharge_extra_taxes=0.1,
        discharge_tva=19.0,
        charge_extra_taxes=0.2,
        charge_tva=9.0,
    )
    lp = _legacy_params(today, tomorrow, now, cycle, p)
    for side, mine_fn, legacy_fn in (
        ("discharge", dis, legacy.calculate_discharge),
        ("charge", chg, legacy.calculate_charge),
    ):
        old = legacy_fn(lp)
        new = mine_fn(today, tomorrow, now, p, cycle)
        crossing = any("/" in q["day"] for q in old.get("periods", []))
        if crossing:
            # intentional fix b: legacy emitted start > end; we split. Totals still match.
            assert len(new["periods"]) == len(old["periods"]) + 1 or len(new["periods"]) > len(old["periods"])
            assert all(q["start"] < q["end"] for q in new["periods"])
            for k in ("status", "slots_needed", "slots_scheduled", "total_kwh", "intervals_used"):
                assert new[k] == old[k], k
            continue
        assert new == old, side
        assert all(q["start"] < q["end"] for q in new["periods"])
