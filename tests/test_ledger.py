"""Tests for custom_components.opcom.ledger (real HA, frozen time)."""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from homeassistant.core import HomeAssistant
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_fire_time_changed,
)

from custom_components.opcom import money
from custom_components.opcom.const import (
    CONF_GRID_POWER_ENTITIES,
    CONF_INVERT_GRID_SIGN,
    DOMAIN,
)
from custom_components.opcom.ledger import OpcomLedger
from custom_components.opcom.models import PriceData, PriceDay
from custom_components.opcom.prices import slot_starts
from custom_components.opcom.settings import OpcomSettings

DAY = date(2026, 3, 10)  # normal day, Bucharest = UTC+2
T0 = datetime(2026, 3, 10, 12, 0, 0, tzinfo=timezone.utc)  # slot aligned
ENT = "sensor.grid_a"
ENT2 = "sensor.grid_b"
PRICE = 400.0  # lei/MWh -> 0.4 lei/kWh


def _prices(price: float | None = PRICE) -> SimpleNamespace:
    today = PriceDay(DAY, [price] * len(slot_starts(DAY))) if price is not None else None
    return SimpleNamespace(data=PriceData(today=today))


async def _make(
    hass: HomeAssistant,
    entities=(ENT,),
    invert: bool = False,
    prices=None,
    entry: MockConfigEntry | None = None,
    settings: OpcomSettings | None = None,
) -> OpcomLedger:
    if entry is None:
        entry = MockConfigEntry(
            domain=DOMAIN,
            data={
                CONF_GRID_POWER_ENTITIES: list(entities),
                CONF_INVERT_GRID_SIGN: invert,
            },
        )
        entry.add_to_hass(hass)
    if settings is None:
        settings = OpcomSettings(hass, entry.entry_id)
    led = OpcomLedger(hass, entry, settings, prices if prices is not None else _prices())
    await led.async_load()
    return led


async def _advance(hass: HomeAssistant, freezer, to: datetime) -> None:
    freezer.move_to(to)
    async_fire_time_changed(hass, to)
    await hass.async_block_till_done()


@pytest.fixture
def start(freezer):
    freezer.move_to(T0)
    return freezer


async def test_constant_import_full_slot(hass: HomeAssistant, start) -> None:
    hass.states.async_set(ENT, "1000")
    led = await _make(hass)
    await led.async_start()
    await _advance(hass, start, T0 + timedelta(minutes=15, seconds=30))

    exp, imp = led.today_energy()
    assert exp == 0.0
    assert imp == pytest.approx(0.25)
    rev, cost, profit = led.today_live()
    assert cost == pytest.approx(0.1)
    assert rev == 0.0
    assert profit == pytest.approx(-0.1)
    rep = led.day_report(DAY)
    assert rep["import_kwh"] == pytest.approx(0.25)
    assert rep["slots_missing"] == 0
    await led.async_stop()


async def test_export_and_state_changes(hass: HomeAssistant, start) -> None:
    hass.states.async_set(ENT, "-2000")
    led = await _make(hass)
    await led.async_start()
    await _advance(hass, start, T0 + timedelta(minutes=7, seconds=30))
    hass.states.async_set(ENT, "-4000")  # last_updated = frozen now
    await hass.async_block_till_done()
    await _advance(hass, start, T0 + timedelta(minutes=16))

    exp, imp = led.today_energy()
    # 7.5 min @ 2 kW + 7.5 min @ 4 kW = 0.25 + 0.5
    assert exp == pytest.approx(0.75)
    assert imp == 0.0
    rev, cost, profit = led.today_live()
    assert rev == pytest.approx(0.3)  # 0.75 * 0.4
    assert cost == 0.0
    assert profit == pytest.approx(0.3)
    await led.async_stop()


async def test_gap_unavailable_marks_missing(hass: HomeAssistant, start) -> None:
    hass.states.async_set(ENT, "unavailable")
    led = await _make(hass)
    await led.async_start()
    await _advance(hass, start, T0 + timedelta(minutes=16))

    assert led.today_energy() == (0.0, 0.0)
    rep = led.day_report(DAY)
    assert rep["slots_missing"] == 1
    assert rep["revenue"] == 0.0 and rep["cost"] == 0.0
    await led.async_stop()


async def test_partial_gap_counts_known_part(hass: HomeAssistant, start) -> None:
    hass.states.async_set(ENT, "1000")
    led = await _make(hass)
    await led.async_start()
    await _advance(hass, start, T0 + timedelta(minutes=10))
    hass.states.async_set(ENT, "unavailable")
    await hass.async_block_till_done()
    await _advance(hass, start, T0 + timedelta(minutes=16))

    # 10 of 15 min covered (>= 50%): 1 kW * 10 min
    assert led.today_energy()[1] == pytest.approx(1000 * 600 / 3600 / 1000, abs=1e-3)
    assert led.day_report(DAY)["slots_missing"] == 0
    await led.async_stop()


async def test_sum_two_entities(hass: HomeAssistant, start) -> None:
    hass.states.async_set(ENT, "1000")
    hass.states.async_set(ENT2, "500")
    led = await _make(hass, entities=(ENT, ENT2))
    await led.async_start()
    await _advance(hass, start, T0 + timedelta(minutes=16))
    assert led.today_energy()[1] == pytest.approx(0.375)  # 1.5 kW * .25h
    await led.async_stop()


async def test_sum_with_one_unknown_uses_known(hass: HomeAssistant, start) -> None:
    hass.states.async_set(ENT, "1000")
    hass.states.async_set(ENT2, "unavailable")
    led = await _make(hass, entities=(ENT, ENT2))
    await led.async_start()
    await _advance(hass, start, T0 + timedelta(minutes=16))
    assert led.today_energy()[1] == pytest.approx(0.25)
    await led.async_stop()


async def test_restart_persistence(hass: HomeAssistant, start) -> None:
    hass.states.async_set(ENT, "1000")
    led = await _make(hass)
    await led.async_start()
    await _advance(hass, start, T0 + timedelta(minutes=16))
    await led.async_stop()

    led2 = await _make(hass, entry=led.entry, settings=led.settings)
    assert led2.today_energy()[1] == pytest.approx(0.25)
    assert led2.today_live()[1] == pytest.approx(0.1)
    # integrator state restored too
    assert led2._integrator.to_dict()["last_power"] == 1000.0
    await led2.async_start()
    await _advance(hass, start, T0 + timedelta(minutes=31))
    # slot 2 only covered from the restart (minute 16) onwards: 14 min @ 1 kW
    assert led2.today_energy()[1] == pytest.approx(0.25 + 14 / 60, abs=1e-3)
    await led2.async_stop()


async def test_tax_change_notifies_without_rebuild(hass: HomeAssistant, start) -> None:
    hass.states.async_set(ENT, "1000")
    led = await _make(hass)
    await led.async_start()
    await _advance(hass, start, T0 + timedelta(minutes=16))
    calls: list[int] = []
    unsub = led.async_add_listener(lambda: calls.append(1))
    assert led.today_live()[1] == pytest.approx(0.1)

    await led.settings.async_set("charge_extra_taxes", 0.2)
    await led.settings.async_set("charge_tva", 10.0)
    assert len(calls) == 2
    # (0.25*0.4 + 0.2*0.25) * 1.1 = 0.165
    assert led.today_live()[1] == pytest.approx(0.165, abs=0.006)
    assert led.day_report(DAY)["cost"] == pytest.approx(0.165, abs=0.006)
    assert led.month_report("2026-03")["month_cost"] == pytest.approx(0.165, abs=0.006)

    # non-tax settings do not notify
    await led.settings.async_set("battery_min_soc", 30.0)
    assert len(calls) == 2
    unsub()
    await led.settings.async_set("discharge_tva", 5.0)
    assert len(calls) == 2
    await led.async_stop()


async def test_discharge_taxes_apply_to_export(hass: HomeAssistant, start) -> None:
    hass.states.async_set(ENT, "-1000")
    led = await _make(hass)
    await led.settings.async_set("discharge_tva", 10.0)
    await led.async_start()
    await _advance(hass, start, T0 + timedelta(minutes=16))
    assert led.today_live()[0] == pytest.approx(0.11)
    await led.async_stop()


async def test_invert_flag(hass: HomeAssistant, start) -> None:
    hass.states.async_set(ENT, "1000")
    led = await _make(hass, invert=True)
    await led.async_start()
    await _advance(hass, start, T0 + timedelta(minutes=16))
    exp, imp = led.today_energy()
    assert exp == pytest.approx(0.25)
    assert imp == 0.0
    assert led.today_live()[0] == pytest.approx(0.1)
    await led.async_stop()


async def test_price_none(hass: HomeAssistant, start) -> None:
    hass.states.async_set(ENT, "1000")
    led = await _make(hass, prices=_prices(None))
    await led.async_start()
    await _advance(hass, start, T0 + timedelta(minutes=16))
    assert led.today_energy()[1] == pytest.approx(0.25)
    assert led.today_live() == (0.0, 0.0, 0.0)
    assert led.ledger[DAY.isoformat()]["slots_missing_price"] == 1
    await led.async_stop()


async def test_price_coordinator_without_data(hass: HomeAssistant, start) -> None:
    hass.states.async_set(ENT, "1000")
    led = await _make(hass, prices=SimpleNamespace(data=None))
    await led.async_start()
    await _advance(hass, start, T0 + timedelta(minutes=16))
    assert led.today_energy()[1] == pytest.approx(0.25)
    await led.async_stop()


async def test_selected_day(hass: HomeAssistant, start) -> None:
    led = await _make(hass)
    assert led.selected_day == DAY
    calls: list[int] = []
    led.async_add_listener(lambda: calls.append(1))
    await led.async_set_selected_day(date(2026, 3, 1))
    assert led.selected_day == date(2026, 3, 1)
    assert calls == [1]


async def test_load_prunes_old_days(hass: HomeAssistant, start) -> None:
    led = await _make(hass)
    await led._store.async_save(
        {
            "ledger": {
                "2024-01-01": {"export_kwh": 1.0, "slots": {}},
                "2026-03-09": {"export_kwh": 2.0, "slots": {}},
            },
            "integrator": {},
        }
    )
    led2 = await _make(hass, entry=led.entry, settings=led.settings)
    assert "2024-01-01" not in led2.ledger
    assert "2026-03-09" in led2.ledger


async def test_month_report_sums_days(hass: HomeAssistant, start) -> None:
    led = await _make(hass)
    money.record_slot(led.ledger, "2026-03-01", 1772000000.0, 1.0, 0.5, False)
    money.record_slot(led.ledger, "2026-03-02", 1772100000.0, -2.0, 0.5, False)
    rep = led.month_report("2026-03")
    assert rep["month_import_kwh"] == 1.0
    assert rep["month_export_kwh"] == 2.0
    assert rep["month_net"] == pytest.approx(0.5)


async def test_backfill_never_raises(hass: HomeAssistant, start) -> None:
    led = await _make(hass)
    await led.async_backfill(3)  # recorder not loaded -> no-op
    await led.async_backfill(0)
    assert led.today_energy() == (0.0, 0.0)


async def test_backfill_recorder_failure_is_swallowed(
    hass: HomeAssistant, start, monkeypatch
) -> None:
    hass.config.components.add("recorder")
    led = await _make(hass)
    await led.async_backfill(2)  # no recorder instance -> exception swallowed
    assert led.today_energy() == (0.0, 0.0)
