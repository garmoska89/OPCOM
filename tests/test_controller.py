"""Tests for the schedule controller (apply / wipe / safety / grace / triggers)."""

from __future__ import annotations

import asyncio
from datetime import datetime, time, timedelta, timezone
from types import SimpleNamespace

import pytest
from homeassistant.core import HomeAssistant, ServiceCall
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_fire_time_changed,
)

from custom_components.opcom.const import CONF_BRAND, CONF_DEVICE, DOMAIN
from custom_components.opcom.controller import OpcomController
from custom_components.opcom.models import PriceDay, PriceData
from custom_components.opcom.settings import OpcomSettings

DEVICE = "solis_s6_eh3p_master"
# 2026-03-10 09:00 Bucharest (EET, UTC+2)
T0 = datetime(2026, 3, 10, 7, 0, 0, tzinfo=timezone.utc)


def local(h: int, m: int = 0, s: int = 0) -> datetime:
    """UTC datetime of Bucharest wall-clock h:m on 2026-03-10."""
    return datetime(2026, 3, 10, h - 2, m, s, tzinfo=timezone.utc)


def make_prices() -> SimpleNamespace:
    """Today: base 500, cheap 12:00-13:00 (100), peak 18:00-19:15 (900)."""
    p = [500.0] * 96
    for k in range(48, 52):
        p[k] = 100.0
    for k in range(72, 77):
        p[k] = 900.0
    day = PriceDay(datetime(2026, 3, 10).date(), p)
    return SimpleNamespace(
        data=PriceData(today=day, tomorrow=None),
        current_price=900.0,
        stats_today={"min": 100.0},
    )


class FakeInverter:
    """Records every inverter write and (optionally) mirrors it into states."""

    def __init__(self, hass: HomeAssistant, ctrl: OpcomController) -> None:
        self.hass = hass
        self.ctrl = ctrl
        self.calls: list[tuple[str, str, dict]] = []
        self.notifications: list[dict] = []
        self.apply_state = True
        self.gate: asyncio.Event | None = None
        self.entered = asyncio.Event()
        for dom, svc in (
            ("switch", "turn_on"),
            ("switch", "turn_off"),
            ("time", "set_value"),
            ("number", "set_value"),
        ):
            hass.services.async_register(dom, svc, self._handle)
        hass.services.async_register(
            "persistent_notification", "create", self._notify
        )

    async def _notify(self, call: ServiceCall) -> None:
        self.notifications.append(dict(call.data))

    async def _handle(self, call: ServiceCall) -> None:
        self.calls.append((call.domain, call.service, dict(call.data)))
        self.entered.set()
        if self.gate is not None:
            await self.gate.wait()
        if not self.apply_state:
            return
        eid = call.data["entity_id"]
        if call.domain == "switch":
            val = "on" if call.service == "turn_on" else "off"
        elif call.domain == "time":
            val = call.data["time"]
        else:
            val = str(call.data["value"])
        self.hass.states.async_set(eid, val)

    # ---- state helpers ----
    def set_slot(
        self,
        side: str = "discharge",
        switch: str = "off",
        start: str = "00:00:00",
        end: str = "00:00:00",
        current: float = 0,
        cutoff: float = 0,
    ) -> None:
        e = self.ctrl.inverter_entity
        self.hass.states.async_set(e(f"{side}_switch"), switch)
        self.hass.states.async_set(e(f"{side}_start"), start)
        self.hass.states.async_set(e(f"{side}_end"), end)
        self.hass.states.async_set(e(f"{side}_current"), str(current))
        self.hass.states.async_set(e(f"{side}_cutoff"), str(cutoff))

    def set_battery(self, soc: float | str = 50, voltage: float | str = 50) -> None:
        self.hass.states.async_set(self.ctrl.inverter_entity("battery_soc"), str(soc))
        self.hass.states.async_set(
            self.ctrl.inverter_entity("battery_voltage"), str(voltage)
        )

    def set_all_idle(self) -> None:
        self.set_battery()
        self.set_slot("discharge")
        self.set_slot("charge")

    @property
    def writes(self) -> list[tuple[str, str, dict]]:
        return self.calls

    def ids(self, side: str = "discharge") -> dict[str, str]:
        e = self.ctrl.inverter_entity
        return {k: e(f"{side}_{k}") for k in ("switch", "start", "end", "current", "cutoff")}


@pytest.fixture
async def setup(hass: HomeAssistant, freezer):
    await hass.config.async_set_time_zone("Europe/Bucharest")
    freezer.move_to(T0)
    entry = MockConfigEntry(
        domain=DOMAIN, data={CONF_BRAND: "Solis", CONF_DEVICE: DEVICE}
    )
    entry.add_to_hass(hass)
    settings = OpcomSettings(hass, entry.entry_id)
    await settings.async_set("cycle_start_time", time(23, 0))
    await settings.async_set("battery_capacity_ah", 100)
    await settings.async_set("battery_max_discharge_a", 25)
    await settings.async_set("min_price_threshold", 600)
    await settings.async_set("max_charge_current_a", 25)
    await settings.async_set("max_charge_price", 200)
    await settings.async_set("charge_target_soc", 80)
    prices = make_prices()
    ctrl = OpcomController(hass, entry, settings, prices)
    ctrl.write_delay = 0
    ctrl.startup_delay = 30  # never fires with frozen time unless a test ticks
    fake = FakeInverter(hass, ctrl)
    fake.set_all_idle()
    yield SimpleNamespace(
        hass=hass, ctrl=ctrl, settings=settings, fake=fake, freezer=freezer,
        prices=prices, entry=entry,
    )
    await ctrl.async_stop()
    await hass.async_block_till_done()


def tick(setup, dt: datetime) -> None:
    setup.freezer.move_to(dt)
    async_fire_time_changed(setup.hass, dt)


# --------------------------------------------------------------------------
# apply / wipe
# --------------------------------------------------------------------------


async def test_entity_ids_and_properties(setup):
    c, f = setup.ctrl, setup.fake
    assert c.inverter_entity("battery_soc") == f"sensor.{DEVICE}_battery_soc"
    assert c.inverter_entity("nope") is None
    assert c.inverter_ready
    assert c.battery_soc == 50.0
    assert c.battery_voltage == 50.0
    f.set_battery("unavailable", 50)
    assert c.battery_soc is None
    assert not c.inverter_ready


async def test_apply_inactive_slot_writes_five_in_order(setup):
    await setup.settings.async_set("auto_discharge", True)
    await setup.hass.async_block_till_done()
    await setup.ctrl.async_recalculate(manual=True)
    ids = setup.fake.ids()
    assert setup.fake.writes == [
        ("time", "set_value", {"entity_id": ids["start"], "time": "18:00:00"}),
        ("time", "set_value", {"entity_id": ids["end"], "time": "19:15:00"}),
        ("number", "set_value", {"entity_id": ids["current"], "value": 25.0}),
        ("number", "set_value", {"entity_id": ids["cutoff"], "value": 20.0}),
        ("switch", "turn_on", {"entity_id": ids["switch"]}),
    ]
    assert setup.ctrl.data["discharge"]["status"] == "ok"
    assert setup.ctrl.data["charge"]["status"] == "disabled"
    # second recalc: slot now matches (fake mirrored the writes) -> nothing
    n = len(setup.fake.writes)
    await setup.ctrl.async_recalculate(manual=True)
    assert len(setup.fake.writes) == n


async def test_matching_slot_writes_nothing(setup):
    setup.settings._values["auto_discharge"] = True  # no listener side effects
    setup.fake.set_slot("discharge", "on", "18:00:00", "19:15:00", 25, 20)
    await setup.ctrl.async_recalculate(manual=True)
    assert setup.fake.writes == []
    assert setup.ctrl.data["discharge"]["periods"][0]["start"] == "18:00"


async def test_active_slot_only_rewrites_end(setup):
    setup.settings._values["auto_discharge"] = True
    setup.freezer.move_to(local(18, 30))
    setup.fake.set_slot("discharge", "on", "18:00:00", "19:00:00", 25, 20)
    await setup.ctrl.async_recalculate(manual=True)
    ids = setup.fake.ids()
    assert setup.fake.writes == [
        ("time", "set_value", {"entity_id": ids["end"], "time": "19:15:00"})
    ]


async def test_active_slot_same_end_no_write(setup):
    setup.settings._values["auto_discharge"] = True
    setup.freezer.move_to(local(18, 30))
    # differs in current but active + same end -> untouched
    setup.fake.set_slot("discharge", "on", "18:00:00", "19:15:00", 10, 10)
    await setup.ctrl.async_recalculate(manual=True)
    assert setup.fake.writes == []


async def test_wipe_when_auto_off_and_not_repeated(setup):
    setup.fake.set_slot("discharge", "on", "18:00:00", "19:00:00", 25, 20)
    await setup.ctrl.async_recalculate(manual=True)
    ids = setup.fake.ids()
    assert setup.fake.writes == [
        ("switch", "turn_off", {"entity_id": ids["switch"]}),
        ("time", "set_value", {"entity_id": ids["start"], "time": "00:00:00"}),
        ("time", "set_value", {"entity_id": ids["end"], "time": "00:00:00"}),
    ]
    await setup.ctrl.async_recalculate(manual=True)
    await setup.ctrl.async_recalculate(manual=True)
    assert len(setup.fake.writes) == 3


async def test_no_periods_wipes_slot(setup):
    setup.settings._values["auto_discharge"] = True
    await setup.settings.async_set("min_price_threshold", 5000)  # nothing qualifies
    setup.fake.set_slot("discharge", "on", "18:00:00", "19:00:00", 25, 20)
    await setup.ctrl.async_recalculate(manual=True)
    assert [c[1] for c in setup.fake.writes] == ["turn_off", "set_value", "set_value"]
    assert setup.ctrl.data["discharge"]["status"] == "skip"


async def test_charge_side_applied_with_target_soc(setup):
    setup.settings._values["auto_charge"] = True
    await setup.ctrl.async_recalculate(manual=True)
    ids = setup.fake.ids("charge")
    assert setup.fake.writes == [
        ("time", "set_value", {"entity_id": ids["start"], "time": "12:00:00"}),
        ("time", "set_value", {"entity_id": ids["end"], "time": "13:00:00"}),
        ("number", "set_value", {"entity_id": ids["current"], "value": 25.0}),
        ("number", "set_value", {"entity_id": ids["cutoff"], "value": 80.0}),
        ("switch", "turn_on", {"entity_id": ids["switch"]}),
    ]
    assert setup.ctrl.data["discharge"]["status"] == "disabled"


async def test_write_delay_is_used(setup, monkeypatch):
    sleeps: list[float] = []
    real_sleep = asyncio.sleep

    async def fake_sleep(d, *a, **k):
        sleeps.append(d)
        await real_sleep(0)

    monkeypatch.setattr("custom_components.opcom.controller.asyncio.sleep", fake_sleep)
    setup.ctrl.write_delay = 1.0
    setup.settings._values["auto_discharge"] = True
    await setup.ctrl.async_recalculate(manual=True)
    assert sleeps == [1.0] * 4  # between the 5 writes


# --------------------------------------------------------------------------
# is_discharging / is_charging
# --------------------------------------------------------------------------


async def test_is_discharging_logic(setup):
    c, f = setup.ctrl, setup.fake
    f.set_slot("discharge", "on", "18:00:00", "19:00:00")
    setup.freezer.move_to(local(17, 59))
    assert not c.is_discharging
    setup.freezer.move_to(local(18, 0))
    assert c.is_discharging
    setup.freezer.move_to(local(18, 59, 59))
    assert c.is_discharging
    setup.freezer.move_to(local(19, 0))
    assert not c.is_discharging
    setup.freezer.move_to(local(18, 30))
    f.set_slot("discharge", "off", "18:00:00", "19:00:00")
    assert not c.is_discharging
    f.set_slot("discharge", "on", "19:00:00", "18:00:00")  # start > end
    assert not c.is_discharging
    f.set_slot("discharge", "on", "18:30:00", "18:30:00")  # start == end
    assert not c.is_discharging
    f.set_slot("discharge", "unavailable", "18:00:00", "19:00:00")
    assert not c.is_discharging
    f.set_slot("charge", "on", "18:00:00", "19:00:00")
    assert c.is_charging


# --------------------------------------------------------------------------
# safety
# --------------------------------------------------------------------------


async def test_safety_soc_below_min_wipes_once(setup):
    s, f, c = setup, setup.fake, setup.ctrl
    s.settings._values["auto_discharge"] = True
    f.set_slot("discharge", "on", "18:00:00", "19:00:00", 25, 20)
    f.apply_state = False  # make dedup observable: states never show "wiped"
    await c.async_start()
    f.set_battery(15)
    await s.hass.async_block_till_done()
    ids = f.ids()
    assert [x[2].get("entity_id") for x in f.writes] == [ids["switch"], ids["start"], ids["end"]]
    f.set_battery(14)
    await s.hass.async_block_till_done()
    f.set_battery(13)
    await s.hass.async_block_till_done()
    assert len(f.writes) == 3
    # recovered above min, then crossing again -> wipes again
    f.set_battery(40)
    await s.hass.async_block_till_done()
    f.set_battery(10)
    await s.hass.async_block_till_done()
    assert len(f.writes) == 6


async def test_safety_notification_gated(setup):
    s, f = setup, setup.fake
    s.settings._values["auto_discharge"] = True
    f.set_slot("discharge", "on", "18:00:00", "19:00:00", 25, 20)
    await s.ctrl.async_start()
    f.set_battery(15)
    await s.hass.async_block_till_done()
    assert f.notifications == []
    # now with notifications on
    s.settings._values["notifications"] = True
    f.set_slot("discharge", "on", "18:00:00", "19:00:00", 25, 20)
    f.set_battery(50)
    await s.hass.async_block_till_done()
    f.set_battery(10)
    await s.hass.async_block_till_done()
    assert [n["notification_id"] for n in f.notifications] == ["opcom_safety_discharge"]


async def test_safety_charge_above_target_wipes(setup):
    s, f = setup, setup.fake
    s.settings._values["auto_charge"] = True
    f.set_slot("charge", "on", "12:00:00", "13:00:00", 25, 80)
    await s.ctrl.async_start()
    f.set_battery(85)
    await s.hass.async_block_till_done()
    ids = f.ids("charge")
    assert [x[2].get("entity_id") for x in f.writes] == [ids["switch"], ids["start"], ids["end"]]


async def test_no_safety_when_auto_off_or_soc_unavailable(setup):
    s, f = setup, setup.fake
    f.set_slot("discharge", "on", "18:00:00", "19:00:00", 25, 20)
    await s.ctrl.async_start()
    f.set_battery(5)
    await s.hass.async_block_till_done()
    assert f.writes == []
    s.settings._values["auto_discharge"] = True
    f.set_battery("unavailable")
    await s.hass.async_block_till_done()
    assert f.writes == []


async def test_min_soc_change_pushes_cutoff_even_when_active(setup):
    s, f = setup, setup.fake
    await s.settings.async_set("auto_discharge", True)
    await s.hass.async_block_till_done()
    f.calls.clear()
    f.set_slot("discharge", "on", "08:00:00", "10:00:00", 25, 20)
    await s.ctrl.async_start()
    await s.settings.async_set("battery_min_soc", 30)
    await s.hass.async_block_till_done()
    ids = f.ids()
    cut = [c for c in f.writes if c[2].get("entity_id") == ids["cutoff"]]
    assert cut == [("number", "set_value", {"entity_id": ids["cutoff"], "value": 30.0})]


async def test_min_soc_change_ignored_when_auto_off(setup):
    s, f = setup, setup.fake
    await s.ctrl.async_start()
    await s.settings.async_set("battery_min_soc", 30)
    await s.hass.async_block_till_done()
    assert f.writes == []


# --------------------------------------------------------------------------
# settings listener: enable / disable
# --------------------------------------------------------------------------


async def test_auto_on_triggers_recalc_and_writes(setup):
    s, f = setup, setup.fake
    await s.ctrl.async_start()
    await s.settings.async_set("auto_discharge", True)
    await s.hass.async_block_till_done()
    assert len(f.writes) == 5
    assert s.settings.get("auto_discharge") is True


async def test_auto_on_with_inverter_missing_flips_back(setup):
    s, f = setup, setup.fake
    f.set_battery("unavailable", "unavailable")
    f.set_slot("discharge", "unavailable", "unavailable", "unavailable", "unavailable", "unavailable")
    await s.ctrl.async_start()
    await s.settings.async_set("auto_discharge", True)
    await s.hass.async_block_till_done()
    assert s.settings.get("auto_discharge") is False
    assert f.writes == []
    # notifications are OFF but this one is always sent
    assert [n["notification_id"] for n in f.notifications] == [
        "opcom_cannot_enable_discharge"
    ]


async def test_auto_charge_cannot_enable_notification_id(setup):
    s, f = setup, setup.fake
    f.set_battery("unknown")
    await s.ctrl.async_start()
    await s.settings.async_set("auto_charge", True)
    await s.hass.async_block_till_done()
    assert s.settings.get("auto_charge") is False
    assert [n["notification_id"] for n in f.notifications] == ["opcom_cannot_enable_charge"]


async def test_auto_off_wipes_and_disables_side(setup):
    s, f = setup, setup.fake
    await s.ctrl.async_start()
    await s.settings.async_set("auto_discharge", True)
    await s.hass.async_block_till_done()
    assert s.ctrl.data["discharge"]["status"] == "ok"
    f.calls.clear()
    await s.settings.async_set("auto_discharge", False)
    await s.hass.async_block_till_done()
    assert [c[1] for c in f.writes] == ["turn_off", "set_value", "set_value"]
    assert s.ctrl.data["discharge"]["status"] == "disabled"
    assert s.ctrl.data["discharge"]["periods"] == []


async def test_disabled_side_in_data(setup):
    setup.settings._values["auto_discharge"] = True
    await setup.ctrl.async_recalculate(manual=True)
    d = setup.ctrl.data
    assert d["charge"]["status"] == "disabled"
    assert d["discharge"]["status"] == "ok"
    assert d["is_discharging"] is False and d["is_charging"] is False
    assert d["current_soc"] == 50.0 and d["battery_voltage"] == 50.0


# --------------------------------------------------------------------------
# unavailable inputs
# --------------------------------------------------------------------------


async def test_unavailable_soc_optimizer_skip_no_writes(setup):
    s, f = setup, setup.fake
    s.settings._values["auto_discharge"] = True
    f.set_battery("unavailable", 50)
    await s.ctrl.async_recalculate(manual=True)
    assert s.ctrl.data["discharge"]["status"] == "skip"
    assert s.ctrl.data["current_soc"] is None
    assert f.writes == []


async def test_unavailable_voltage_optimizer_skip_no_writes(setup):
    s, f = setup, setup.fake
    s.settings._values["auto_discharge"] = True
    f.set_battery(50, "unknown")
    await s.ctrl.async_recalculate(manual=True)
    assert s.ctrl.data["discharge"]["status"] == "skip"
    assert f.writes == []


async def test_price_day_with_wrong_date_is_ignored(setup):
    s = setup
    s.settings._values["auto_discharge"] = True
    s.prices.data.today = PriceDay(datetime(2026, 3, 9).date(), [900.0] * 96)
    await s.ctrl.async_recalculate(manual=True)
    assert s.ctrl.data["discharge"]["status"] == "skip"
    assert s.fake.writes == []


# --------------------------------------------------------------------------
# grace logic
# --------------------------------------------------------------------------


async def test_grace_two_ticks_then_off_with_one_notification(setup):
    s, f = setup, setup.fake
    s.ctrl.started_at = dt_util.utcnow() - timedelta(hours=1)
    s.settings._values["auto_discharge"] = True
    s.settings._values["auto_charge"] = True
    f.set_battery("unavailable")
    await s.ctrl.async_recalculate(manual=True)  # tick 1: just count
    await s.hass.async_block_till_done()
    assert s.settings.get("auto_discharge") and s.settings.get("auto_charge")
    assert f.notifications == []
    await s.ctrl.async_recalculate(manual=True)  # tick 2: give up
    await s.hass.async_block_till_done()
    assert s.settings.get("auto_discharge") is False
    assert s.settings.get("auto_charge") is False
    assert [n["notification_id"] for n in f.notifications] == ["opcom_inverter_lost"]
    await s.ctrl.async_recalculate(manual=True)
    await s.hass.async_block_till_done()
    assert len(f.notifications) == 1
    assert f.writes == []


async def test_grace_counter_resets_when_ready_again(setup):
    s, f = setup, setup.fake
    s.ctrl.started_at = dt_util.utcnow() - timedelta(hours=1)
    s.settings._values["auto_discharge"] = True
    f.set_battery("unavailable")
    await s.ctrl.async_recalculate(manual=True)  # missing = 1
    f.set_battery(50)
    await s.ctrl.async_recalculate(manual=True)  # ready -> reset
    f.set_battery("unavailable")
    await s.ctrl.async_recalculate(manual=True)  # missing = 1 again
    await s.hass.async_block_till_done()
    assert s.settings.get("auto_discharge") is True
    assert not [n for n in f.notifications if n["notification_id"] == "opcom_inverter_lost"]


async def test_no_switch_off_during_first_10_minutes_after_start(setup):
    s, f = setup, setup.fake
    s.ctrl.started_at = dt_util.utcnow()
    s.settings._values["auto_discharge"] = True
    f.set_battery("unavailable")
    for _ in range(4):
        await s.ctrl.async_recalculate(manual=True)
    await s.hass.async_block_till_done()
    assert s.settings.get("auto_discharge") is True
    assert f.notifications == []
    assert f.writes == []
    s.freezer.tick(timedelta(minutes=11))
    await s.ctrl.async_recalculate(manual=True)
    await s.hass.async_block_till_done()
    assert s.settings.get("auto_discharge") is False
    assert [n["notification_id"] for n in f.notifications] == ["opcom_inverter_lost"]


# --------------------------------------------------------------------------
# lock
# --------------------------------------------------------------------------


async def test_no_concurrent_recalcs_and_manual_queues(setup):
    s, f = setup, setup.fake
    s.settings._values["auto_discharge"] = True
    runs = 0
    real = s.ctrl.compute

    def counting():
        nonlocal runs
        runs += 1
        return real()

    s.ctrl.compute = counting
    f.gate = asyncio.Event()
    first = asyncio.create_task(s.ctrl.async_recalculate())
    await f.entered.wait()
    assert runs == 1
    # non-manual trigger while running -> skipped immediately
    await s.ctrl.async_recalculate()
    assert runs == 1
    # manual trigger waits for the first to finish
    manual = asyncio.create_task(s.ctrl.async_recalculate(manual=True))
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    assert not manual.done()
    assert runs == 1
    f.gate.set()
    await first
    await manual
    assert runs == 2


# --------------------------------------------------------------------------
# triggers
# --------------------------------------------------------------------------


async def _count_recalcs(ctrl: OpcomController) -> list[bool]:
    calls: list[bool] = []

    async def fake(manual: bool = False) -> None:
        calls.append(manual)

    ctrl.async_recalculate = fake  # type: ignore[method-assign]
    return calls


async def test_recalc_tick_alignment(setup):
    s = setup
    s.settings._values["auto_discharge"] = True
    s.settings._values["recalc_interval_min"] = 15.0
    calls = await _count_recalcs(s.ctrl)
    s.ctrl.startup_delay = 0
    await s.ctrl.async_start()
    await s.hass.async_block_till_done()
    calls.clear()  # startup recalc
    fired = []
    for minute in (0, 5, 10, 15, 20, 30, 45):
        tick(s, local(9, minute))
        await s.hass.async_block_till_done()
        fired.append(len(calls))
    # 09:00 yes, :05 :10 no, :15 yes, :20 no, :30 yes, :45 yes
    assert fired == [1, 1, 1, 2, 2, 3, 4]


async def test_recalc_tick_skipped_when_both_auto_off(setup):
    s = setup
    calls = await _count_recalcs(s.ctrl)
    await s.ctrl.async_start()
    await s.hass.async_block_till_done()
    tick(s, local(9, 0))
    await s.hass.async_block_till_done()
    assert calls == []


async def test_window_end_triggers_recalc(setup):
    s, f = setup, setup.fake
    s.settings._values["auto_discharge"] = True
    s.freezer.move_to(local(18, 59, 0))
    f.set_slot("discharge", "on", "18:00:00", "19:00:00", 25, 20)
    calls = await _count_recalcs(s.ctrl)
    await s.ctrl.async_start()
    await s.hass.async_block_till_done()
    calls.clear()
    assert s.ctrl.is_discharging
    tick(s, local(19, 0))  # minute tick: window over
    await s.hass.async_block_till_done()
    assert len(calls) >= 1
    assert s.ctrl.data["is_discharging"] is False


async def test_window_end_with_auto_off_does_not_recalc(setup):
    s, f = setup, setup.fake
    s.freezer.move_to(local(18, 59, 0))
    f.set_slot("discharge", "on", "18:00:00", "19:00:00", 25, 20)
    calls = await _count_recalcs(s.ctrl)
    await s.ctrl.async_start()
    tick(s, local(19, 0))
    await s.hass.async_block_till_done()
    assert calls == []


async def test_inverter_state_change_pushes_flags(setup):
    s, f = setup, setup.fake
    await s.ctrl.async_start()
    assert s.ctrl.data["is_discharging"] is False
    s.freezer.move_to(local(18, 30))
    f.set_slot("discharge", "on", "18:00:00", "19:00:00", 25, 20)
    await s.hass.async_block_till_done()
    assert s.ctrl.data["is_discharging"] is True


async def test_startup_recalc_after_delay(setup):
    s, f = setup, setup.fake
    s.settings._values["auto_discharge"] = True
    s.ctrl.startup_delay = 30
    await s.ctrl.async_start()
    await s.hass.async_block_till_done()
    assert f.writes == []
    tick(s, T0 + timedelta(seconds=31))
    await s.hass.async_block_till_done()
    assert len(f.writes) == 5


async def test_startup_recalc_skipped_when_no_auto(setup):
    s, f = setup, setup.fake
    await s.ctrl.async_start()
    await s.hass.async_block_till_done()
    assert f.writes == []
    assert s.ctrl.data["discharge"]["status"] == "pending"


async def test_async_stop_unsubscribes(setup):
    s, f = setup, setup.fake
    await s.ctrl.async_start()
    await s.ctrl.async_stop()
    await s.settings.async_set("auto_discharge", True)
    await s.hass.async_block_till_done()
    assert f.writes == []


# --------------------------------------------------------------------------
# notifications
# --------------------------------------------------------------------------


async def test_schedule_notification_gated_by_setting(setup):
    s, f = setup, setup.fake
    s.settings._values["auto_discharge"] = True
    await s.ctrl.async_recalculate(manual=True)
    assert f.notifications == []
    s.settings._values["notifications"] = True
    await s.ctrl.async_recalculate(manual=True)
    assert len(f.notifications) == 1
    n = f.notifications[0]
    assert n["notification_id"] == "opcom_schedule"
    assert n["title"] == "OPCOM Schedule"
    assert n["message"].startswith("[09:00] Discharge: W1: 18:00-19:15")
    assert n["message"].endswith("| Charge: disabled")


async def test_price_active_attribute_helper(setup):
    s, f = setup, setup.fake
    assert s.ctrl.price_active("discharge") == 0.0  # idle -> 0 (a chart area fills from the axis origin)
    s.freezer.move_to(local(18, 30))
    f.set_slot("discharge", "on", "18:00:00", "19:00:00")
    assert s.ctrl.price_active("discharge") == 900.0
