"""Unit tests for custom_components/opcom/money.py (pure, no HA)."""

from __future__ import annotations

import importlib.util
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest

_MODULE_PATH = Path(__file__).resolve().parents[1] / "custom_components" / "opcom" / "money.py"
_spec = importlib.util.spec_from_file_location("opcom_money_under_test", _MODULE_PATH)
money = importlib.util.module_from_spec(_spec)
sys.modules["opcom_money_under_test"] = money
_spec.loader.exec_module(money)

Taxes = money.Taxes
SlotIntegrator = money.SlotIntegrator

T0 = datetime(2026, 3, 14, 10, 0, 0, tzinfo=timezone.utc).timestamp()  # slot aligned
DAY = "2026-03-14"


def ts(h: int, m: int = 0, s: int = 0) -> float:
    return datetime(2026, 3, 14, h, m, s, tzinfo=timezone.utc).timestamp()


# ---------------------------------------------------------------- taxes ----


def test_apply_taxes_legacy_example():
    # spot 1.00, extra 0.75, TVA 19 -> 2.0825 per kWh
    assert money.apply_taxes(1.0, 1.0, 0.75, 19.0) == pytest.approx(2.0825)
    assert money.apply_taxes(2.0, 2.0, 0.75, 19.0) == pytest.approx(4.165)


def test_apply_taxes_defaults_unchanged():
    assert money.apply_taxes(3.21, 5.0, 0.0, 0.0) == pytest.approx(3.21)
    t = Taxes()
    assert (t.charge_extra, t.charge_tva, t.discharge_extra, t.discharge_tva) == (0, 0, 0, 0)


def test_taxes_frozen():
    with pytest.raises(Exception):
        Taxes().charge_extra = 1.0  # type: ignore[misc]


def test_energy_per_slot_from_power():
    assert money.energy_per_slot_from_power(1000, 900) == pytest.approx(0.25)
    assert money.energy_per_slot_from_power(1000, 900, invert=True) == pytest.approx(-0.25)


def test_slot_key_roundtrip():
    k = money.slot_key(T0)
    assert k == "2026-03-14T10:00:00+00:00"
    assert money.slot_ts_from_key(k) == T0


# ------------------------------------------------------------ integrator ----


def test_constant_power_fills_slots():
    integ = SlotIntegrator()
    integ.add_sample(T0, 1000.0)
    integ.add_sample(T0 + 900, 1000.0)
    integ.add_sample(T0 + 1800, 1000.0)
    res = integ.flush(T0 + 1800)
    assert [r.slot_start_ts for r in res] == [T0, T0 + 900]
    for r in res:
        assert r.net_kwh == pytest.approx(0.25)
        assert r.covered_seconds == pytest.approx(900)
        assert not r.missing


def test_split_across_slot_boundary():
    integ = SlotIntegrator()
    integ.add_sample(T0 + 600, 1200.0)  # 600 s before boundary at T0+900? no: 300 s
    integ.add_sample(T0 + 1200, 0.0)  # 1200 W from +600 to +1200 -> 300 s + 300 s
    integ.add_sample(T0 + 1800, 0.0)
    res = integ.flush(T0 + 1800)
    first, second = res[0], res[1]
    assert first.slot_start_ts == T0
    assert first.net_kwh == pytest.approx(1200 * 300 / 3.6e6)
    assert first.covered_seconds == pytest.approx(300)
    assert first.missing  # only 300 of 900 s covered
    assert second.net_kwh == pytest.approx(1200 * 300 / 3.6e6)
    assert second.covered_seconds == pytest.approx(900)  # 300 s @1200 + 600 s @0


def test_one_sample_spanning_many_slots_limited_by_max_hold():
    integ = SlotIntegrator()  # max_hold 900
    integ.add_sample(T0, 1000.0)
    integ.add_sample(T0 + 3600, 1000.0)  # one hour later
    res = integ.flush(T0 + 3600)
    assert len(res) == 4
    assert res[0].net_kwh == pytest.approx(0.25) and not res[0].missing
    for r in res[1:]:
        assert r.covered_seconds == 0 and r.missing and r.net_kwh == 0.0


def test_max_hold_never_extrapolates_into_future():
    integ = SlotIntegrator()
    integ.add_sample(T0, 1000.0)
    # nothing else arrives; flush a lot later
    res = integ.flush(T0 + 4 * 900)
    assert res[0].covered_seconds == pytest.approx(900)
    assert res[0].net_kwh == pytest.approx(0.25)
    assert all(r.missing and r.net_kwh == 0 for r in res[1:])


def test_max_hold_partial_inside_slot():
    integ = SlotIntegrator(max_hold_s=300)
    integ.add_sample(T0, 1000.0)
    res = integ.flush(T0 + 900)
    assert res[0].covered_seconds == pytest.approx(300)
    assert res[0].missing  # < 50 %


def test_none_is_gap():
    integ = SlotIntegrator()
    integ.add_sample(T0, 1000.0)
    integ.add_sample(T0 + 200, None)  # unavailable for 400 s
    integ.add_sample(T0 + 600, 1000.0)
    integ.add_sample(T0 + 900, 0.0)
    res = integ.flush(T0 + 900)
    assert res[0].covered_seconds == pytest.approx(200 + 300)
    assert res[0].net_kwh == pytest.approx(1000 * 500 / 3.6e6)
    assert not res[0].missing  # 500/900 >= 50 %


def test_low_coverage_flagged_missing():
    integ = SlotIntegrator()
    integ.add_sample(T0, 1000.0)
    integ.add_sample(T0 + 400, None)
    integ.add_sample(T0 + 900, None)
    res = integ.flush(T0 + 900)
    assert res[0].covered_seconds == pytest.approx(400)
    assert res[0].missing


def test_open_slot_kept_and_closed_dropped():
    integ = SlotIntegrator()
    integ.add_sample(T0, 1000.0)
    integ.add_sample(T0 + 1000, 1000.0)
    first = integ.flush(T0 + 1000)
    assert [r.slot_start_ts for r in first] == [T0]
    # flush again, same time -> nothing new
    assert integ.flush(T0 + 1000) == []
    integ.add_sample(T0 + 1800, 1000.0)
    second = integ.flush(T0 + 1800)
    assert [r.slot_start_ts for r in second] == [T0 + 900]
    assert second[0].covered_seconds == pytest.approx(800)
    assert second[0].net_kwh == pytest.approx(1000 * 800 / 3.6e6)


def test_flush_before_any_sample():
    assert SlotIntegrator().flush(T0) == []


def test_out_of_order_ignored():
    integ = SlotIntegrator()
    integ.add_sample(T0 + 100, 1000.0)
    integ.add_sample(T0 + 50, 5000.0)
    integ.add_sample(T0 + 900, 0.0)
    res = integ.flush(T0 + 900)
    assert res[0].net_kwh == pytest.approx(1000 * 800 / 3.6e6)


def test_invert_flag():
    integ = SlotIntegrator(invert=True)
    integ.add_sample(T0, 1000.0)
    integ.add_sample(T0 + 900, 1000.0)
    res = integ.flush(T0 + 900)
    assert res[0].net_kwh == pytest.approx(-0.25)


def test_negative_power_is_export():
    integ = SlotIntegrator()
    integ.add_sample(T0, -2000.0)
    integ.add_sample(T0 + 900, -2000.0)
    assert integ.flush(T0 + 900)[0].net_kwh == pytest.approx(-0.5)


def test_serialisation_round_trip_mid_slot():
    integ = SlotIntegrator()
    integ.add_sample(T0, 1000.0)
    integ.add_sample(T0 + 300, 2000.0)
    blob = json.loads(json.dumps(integ.to_dict()))
    restored = SlotIntegrator.from_dict(blob)
    assert restored.to_dict() == integ.to_dict()
    for i in (integ, restored):
        i.add_sample(T0 + 900, 0.0)
    a = integ.flush(T0 + 900)
    b = restored.flush(T0 + 900)
    assert a == b
    assert a[0].net_kwh == pytest.approx((1000 * 300 + 2000 * 600) / 3.6e6)


def test_from_dict_empty_and_overrides():
    i = SlotIntegrator.from_dict(None, invert=True, max_hold_s=60)
    assert i.invert and i.max_hold_s == 60
    assert i.flush(T0) == []


# ---------------------------------------------------------------- ledger ----


def test_record_slot_import_export_and_prices():
    led: dict = {}
    money.record_slot(led, DAY, T0, 0.25, 1.0, False)  # import
    money.record_slot(led, DAY, T0 + 900, -0.5, 2.0, False)  # export
    rec = led[DAY]
    assert rec["import_kwh"] == pytest.approx(0.25)
    assert rec["import_raw"] == pytest.approx(0.25)
    assert rec["export_kwh"] == pytest.approx(0.5)
    assert rec["export_raw"] == pytest.approx(1.0)
    assert set(rec["slots"]) == {money.slot_key(T0), money.slot_key(T0 + 900)}
    assert rec["slots"][money.slot_key(T0)] == {"e": 0.0, "i": 0.25, "er": 0.0, "ir": 0.25}
    json.dumps(led)  # JSON serialisable


def test_record_slot_idempotent_replaces():
    led: dict = {}
    money.record_slot(led, DAY, T0, 0.25, 1.0, False)
    money.record_slot(led, DAY, T0, 0.25, 1.0, False)
    assert led[DAY]["import_kwh"] == pytest.approx(0.25)
    # backfill with different data replaces rather than adds
    money.record_slot(led, DAY, T0, -0.1, 2.0, False)
    rec = led[DAY]
    assert rec["import_kwh"] == 0.0 and rec["import_raw"] == 0.0
    assert rec["export_kwh"] == pytest.approx(0.1)
    assert rec["export_raw"] == pytest.approx(0.2)
    assert len(rec["slots"]) == 1


def test_record_slot_missing_price():
    led: dict = {}
    money.record_slot(led, DAY, T0, 0.25, None, False)
    rec = led[DAY]
    assert rec["import_kwh"] == pytest.approx(0.25)
    assert rec["import_raw"] == 0.0
    assert rec["slots_missing_price"] == 1
    assert rec["slots_missing"] == 0
    # backfilled with a price -> counter drops
    money.record_slot(led, DAY, T0, 0.25, 1.0, False)
    assert rec["slots_missing_price"] == 0
    assert rec["import_raw"] == pytest.approx(0.25)


def test_record_slot_missing_counts_and_adds_nothing():
    led: dict = {}
    money.record_slot(led, DAY, T0, 0.1, 1.0, True)
    rec = led[DAY]
    assert rec["slots_missing"] == 1
    assert rec["import_kwh"] == 0.0 and rec["export_kwh"] == 0.0
    money.record_slot(led, DAY, T0, 0.1, 1.0, True)
    assert rec["slots_missing"] == 1  # idempotent


def test_negative_price_export_loses_money():
    led: dict = {}
    money.record_slot(led, DAY, T0, -1.0, -0.1, False)
    assert led[DAY]["export_raw"] == pytest.approx(-0.1)


def test_legacy_example_constant_import():
    """+1000 W import at 1.0 lei/kWh for 0.75 kWh (3 slots) with legacy taxes."""
    integ = SlotIntegrator()
    for k in range(4):
        integ.add_sample(T0 + k * 900, 1000.0)
    led: dict = {}
    for r in integ.flush(T0 + 3 * 900):
        money.record_slot(led, DAY, r.slot_start_ts, r.net_kwh, 1.0, r.missing)
    taxes = Taxes(charge_extra=0.75, charge_tva=19.0)
    rep = money.day_report(led, DAY, taxes)
    assert rep["import_kwh"] == pytest.approx(0.75)
    assert rep["export_kwh"] == 0.0
    assert rep["cost"] == pytest.approx(0.75 * 2.0825, abs=0.005)  # 1.56
    assert rep["cost"] == 1.56
    assert rep["revenue"] == 0.0
    assert rep["net"] == -1.56
    assert rep["slots_missing"] == 0
    # no taxes -> raw
    rep0 = money.day_report(led, DAY, Taxes())
    assert rep0["cost"] == 0.75


def test_day_report_zeros_when_absent():
    rep = money.day_report({}, DAY, Taxes())
    assert rep == {
        "day": DAY, "export_kwh": 0.0, "import_kwh": 0.0, "revenue": 0.0,
        "cost": 0.0, "net": 0.0, "slots_missing": 0,
    }


def test_taxes_change_without_rebuild_and_apply_per_direction():
    led: dict = {}
    money.record_slot(led, DAY, T0, -1.0, 1.0, False)  # export 1 kWh @ 1.0
    money.record_slot(led, DAY, T0 + 900, 2.0, 1.0, False)  # import 2 kWh @ 1.0
    a = money.day_report(led, DAY, Taxes())
    assert (a["revenue"], a["cost"], a["net"]) == (1.0, 2.0, -1.0)
    b = money.day_report(led, DAY, Taxes(discharge_extra=0.75, discharge_tva=19.0))
    assert b["revenue"] == pytest.approx(2.08)  # 2.0825
    assert b["cost"] == 2.0  # charge taxes untouched
    c = money.day_report(led, DAY, Taxes(charge_extra=0.5, charge_tva=10.0))
    assert c["cost"] == pytest.approx((2.0 + 0.5 * 2) * 1.1, abs=0.005)
    assert c["revenue"] == 1.0


def test_live_today_money_uses_per_slot_prices():
    led: dict = {}
    money.record_slot(led, DAY, T0, -1.0, 0.2, False)  # export 1 kWh @ 0.2
    money.record_slot(led, DAY, T0 + 900, -1.0, 0.8, False)  # export 1 kWh @ 0.8
    money.record_slot(led, DAY, T0 + 1800, 1.0, 0.5, False)
    rev, cost, profit = money.live_today_money(led[DAY], Taxes())
    assert rev == pytest.approx(1.0)  # 0.2 + 0.8, avg price would give same here
    assert cost == pytest.approx(0.5)
    assert profit == pytest.approx(0.5)
    # skewed: avg-price approach would differ (2 kWh * avg(0.2,0.8)=1.0 vs weighted)
    led2: dict = {}
    money.record_slot(led2, DAY, T0, -3.0, 0.2, False)
    money.record_slot(led2, DAY, T0 + 900, -1.0, 0.8, False)
    rev2, _, _ = money.live_today_money(led2[DAY], Taxes())
    assert rev2 == pytest.approx(1.4)  # not 4 * 0.5 = 2.0
    assert money.live_today_money(None, Taxes()) == (0.0, 0.0, 0.0)
    rev3, _, _ = money.live_today_money(led2[DAY], Taxes(discharge_tva=19.0))
    assert rev3 == pytest.approx(1.4 * 1.19, abs=0.005)


# ----------------------------------------------------------------- month ----


def _three_day_ledger() -> dict:
    led: dict = {}
    for day, exp, imp in (("2026-03-01", 1.0, 2.0), ("2026-03-02", 2.0, 1.0), ("2026-03-03", 4.0, 0.0)):
        base = datetime.fromisoformat(day + "T10:00:00+00:00").timestamp()
        money.record_slot(led, day, base, -exp, 1.0, False)
        if imp:
            money.record_slot(led, day, base + 900, imp, 1.0, False)
    # other month must not leak
    money.record_slot(led, "2026-02-28", T0, -100.0, 1.0, False)
    return led


def test_month_report_all_days():
    led = _three_day_ledger()
    rep = money.month_report(led, "2026-03", Taxes())
    assert rep["month"] == "2026-03"
    assert rep["month_days_counted"] == 31
    assert rep["month_export_kwh"] == pytest.approx(7.0)
    assert rep["month_import_kwh"] == pytest.approx(3.0)
    assert rep["month_revenue"] == pytest.approx(7.0)
    assert rep["month_cost"] == pytest.approx(3.0)
    assert rep["month_net"] == pytest.approx(4.0)


def test_month_report_up_to_day_variants():
    led = _three_day_ledger()
    for upto in ("2026-03-02", 2):
        rep = money.month_report(led, "2026-03", Taxes(), up_to_day=upto)
        assert rep["month_days_counted"] == 2
        assert rep["month_export_kwh"] == pytest.approx(3.0)
        assert rep["month_import_kwh"] == pytest.approx(3.0)
    rep = money.month_report(led, "2026-03", Taxes(), up_to_day="2026-04-10")
    assert rep["month_days_counted"] == 31
    rep = money.month_report(led, "2026-03", Taxes(), up_to_day="2026-02-10")
    assert rep["month_days_counted"] == 0 and rep["month_export_kwh"] == 0.0
    rep = money.month_report(led, "2026-02", Taxes())
    assert rep["month_days_counted"] == 28


def test_month_report_taxes_per_day_like_legacy():
    led = _three_day_ledger()
    taxes = Taxes(charge_extra=0.75, charge_tva=19.0, discharge_extra=0.5, discharge_tva=9.0)
    rep = money.month_report(led, "2026-03", taxes)
    exp_rev = sum(money.apply_taxes(e, e, 0.5, 9.0) for e in (1.0, 2.0, 4.0))
    exp_cost = sum(money.apply_taxes(i, i, 0.75, 19.0) for i in (2.0, 1.0))
    assert rep["month_revenue"] == pytest.approx(exp_rev, abs=0.005)
    assert rep["month_cost"] == pytest.approx(exp_cost, abs=0.005)
    assert rep["month_net"] == pytest.approx(exp_rev - exp_cost, abs=0.01)


# ----------------------------------------------------------------- prune ----


def test_prune_ledger():
    led = {"2024-01-01": {"export_kwh": 1}, "2025-12-01": {"export_kwh": 2}, "2026-03-14": {"slots": {}}}
    out = money.prune_ledger(led, today_key="2026-03-14", keep_days=400)
    assert "2024-01-01" not in out
    assert set(out) == {"2025-12-01", "2026-03-14"}
    assert set(led) == {"2024-01-01", "2025-12-01", "2026-03-14"}  # input untouched
    out["2026-03-14"]["slots"]["x"] = 1
    assert led["2026-03-14"]["slots"] == {}  # deep copy
    out2 = money.prune_ledger(led, "2026-03-14", 10)
    assert set(out2) == {"2026-03-14"}


def test_local_day_key_uses_market_tz():
    # 22:30 UTC on Mar 14 is already Mar 15 in Bucharest (UTC+2)
    assert money.local_day_key(ts(22, 30)) == "2026-03-15"
    assert money.local_day_key(ts(10, 0)) == "2026-03-14"
