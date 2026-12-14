"""End-to-end: real integration, mocked OPCOM feed + fake Solis inverter."""

from __future__ import annotations

from datetime import timedelta
from zoneinfo import ZoneInfo

from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_fire_time_changed,
    async_mock_service,
)
from pytest_homeassistant_custom_component.test_util.aiohttp import AiohttpClientMocker

from custom_components.opcom.const import (
    CONF_BRAND,
    CONF_CURRENCY,
    CONF_DEVICE,
    CONF_GRID_POWER_ENTITIES,
    CONF_INVERT_GRID_SIGN,
    DOMAIN,
    MARKET_TZ,
    OPCOM_URL,
)

DEV = "solis_s6_eh3p_master"


def _feed(day: str, prices: list[float]) -> str:
    body = f"<strong>Data: {day}</strong><br><br>"
    for i, p in enumerate(prices, 1):
        body += (
            f"<strong>Interval {i}</strong><br>Preț [lei/MWh]: {p}<br>"
            f"Volum tranzacționat [MWh]: 10.0<br><br>"
        )
    return f'<rss><channel><item><description><![CDATA[{body}]]></description></item></channel></rss>'


def _set_inverter(hass: HomeAssistant, soc: float = 50.0) -> None:
    hass.states.async_set(f"sensor.{DEV}_battery_soc", str(soc))
    hass.states.async_set(f"sensor.{DEV}_battery_voltage", "50")
    hass.states.async_set(f"sensor.{DEV}_grid_power_net", "0")
    hass.states.async_set(f"switch.{DEV}_grid_time_of_use_discharge_period_1", "off")
    hass.states.async_set(f"switch.{DEV}_grid_time_of_use_charging_period_1", "off")
    for suffix in (
        "grid_time_of_use_discharge_start_slot_1",
        "grid_time_of_use_discharge_end_slot_1",
        "grid_time_of_use_charge_start_slot_1",
        "grid_time_of_use_charge_end_slot_1",
    ):
        hass.states.async_set(f"time.{DEV}_{suffix}", "00:00:00")
    for suffix in (
        "grid_time_of_use_discharge_battery_current_slot_1",
        "grid_time_of_use_discharge_cut_off_soc_slot_1",
        "grid_time_of_use_charge_battery_current_slot_1",
        "grid_time_of_use_charge_cut_off_soc_slot_1",
    ):
        hass.states.async_set(f"number.{DEV}_{suffix}", "0")


async def _setup(hass: HomeAssistant, aioclient_mock: AiohttpClientMocker):
    # OPCOM days are Romanian market days, independent of the HA time zone
    # (the test harness runs HA in US/Pacific).
    today = dt_util.now().astimezone(ZoneInfo(MARKET_TZ)).date().isoformat()
    # cheap morning, expensive evening: charge should pick the cheap slots
    prices = [200.0] * 48 + [900.0] * 48
    aioclient_mock.get(OPCOM_URL, text=_feed(today, prices))
    _set_inverter(hass)
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="OPCOM",
        unique_id=DOMAIN,
        data={
            CONF_BRAND: "Solis",
            CONF_DEVICE: DEV,
            CONF_GRID_POWER_ENTITIES: [f"sensor.{DEV}_grid_power_net"],
            CONF_INVERT_GRID_SIGN: False,
            CONF_CURRENCY: "RON",
        },
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


async def test_boot_prices_and_entities(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    entry = await _setup(hass, aioclient_mock)

    assert hass.states.get("sensor.opcom_current_price") is not None
    assert hass.states.get("sensor.opcom_today_min").state == "200.0"
    assert hass.states.get("sensor.opcom_today_max").state == "900.0"
    assert hass.states.get("binary_sensor.opcom_tomorrow_available").state == "off"
    assert hass.states.get("sensor.opcom_fetch_status").state in ("NEW_DAY", "SAME_DATA")
    # settings entities with legacy-compatible ids and defaults
    assert hass.states.get("number.opcom_charge_extra_taxes").state == "0.0"
    assert hass.states.get("number.opcom_charge_tva").state == "0.0"
    assert hass.states.get("switch.opcom_auto_charge").state == "off"

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


async def test_auto_charge_writes_inverter_then_taxes_change_money(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, freezer
) -> None:
    # 08:10 Bucharest: the cheap (first 12 h) slots are still ahead -> deterministic
    freezer.move_to("2026-12-14 06:10:00+00:00")
    entry = await _setup(hass, aioclient_mock)
    rt = entry.runtime_data
    rt.controller.write_delay = 0

    on = async_mock_service(hass, "switch", "turn_on")
    set_time = async_mock_service(hass, "time", "set_value")
    set_num = async_mock_service(hass, "number", "set_value")
    async_mock_service(hass, "switch", "turn_off")

    # low SoC so a charge window is needed; cheap slots exist only in the morning,
    # so freeze "now" inside the cheap part of the day to guarantee a window.
    hass.states.async_set(f"sensor.{DEV}_battery_soc", "20")
    await hass.services.async_call(
        "number", "set_value",
        {"entity_id": "number.opcom_max_charge_price", "value": 500}, blocking=True,
    )
    await rt.settings.async_set("auto_charge", True)
    await hass.async_block_till_done()
    await rt.controller.async_recalculate(manual=True)
    await hass.async_block_till_done()

    sched = hass.states.get("sensor.opcom_schedule")
    assert sched is not None
    charge = sched.attributes["charge"]
    assert charge["status"] == "ok"
    assert charge["periods"], "ok status must carry at least one window"
    assert charge["periods"][0]["start"] == "08:00"
    assert charge["periods"][0]["end"] == "12:00"
    # the optimizer result reached the inverter: window times, current and cut-off
    written_times = [c.data["time"] for c in set_time]
    assert "08:00:00" in written_times and "12:00:00" in written_times
    written_nums = {c.data["entity_id"].rsplit("_slot_1", 1)[0].split("charge_")[-1]: c.data["value"] for c in set_num}
    assert 100.0 in [c.data["value"] for c in set_num]   # max charge current
    assert 80.0 in [c.data["value"] for c in set_num]    # charge target SoC cut-off
    assert on, "charge switch was turned on"
    if True:
        # taxes never change which slots are picked, only the displayed money
        base_money = charge["total_cost_lei"]
        await rt.settings.async_set("charge_extra_taxes", 0.75)
        await rt.settings.async_set("charge_tva", 19)
        await rt.controller.async_recalculate(manual=True)
        await hass.async_block_till_done()
        charge2 = hass.states.get("sensor.opcom_schedule").attributes["charge"]
        assert [p["start"] for p in charge2["periods"]] == [p["start"] for p in charge["periods"]]
        assert charge2["total_cost_lei"] > base_money

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


async def test_ledger_money_follows_taxes(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, freezer
) -> None:
    entry = await _setup(hass, aioclient_mock)
    rt = entry.runtime_data

    # 1000 W import for 30 minutes
    for _ in range(31):
        hass.states.async_set(f"sensor.{DEV}_grid_power_net", "1000")
        freezer.tick(timedelta(minutes=1))
        async_fire_time_changed(hass)
        await hass.async_block_till_done()
    hass.states.async_set(f"sensor.{DEV}_grid_power_net", "0")
    freezer.tick(timedelta(minutes=16))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    imp_kwh = rt.ledger.today_energy()[1]
    assert imp_kwh > 0.3
    _, cost0, _ = rt.ledger.today_live()
    await rt.settings.async_set("charge_extra_taxes", 0.75)
    await rt.settings.async_set("charge_tva", 19)
    _, cost1, _ = rt.ledger.today_live()
    # same kWh, taxes applied at read time without any rebuild
    assert cost1 > cost0
    assert abs(cost1 - (cost0 + 0.75 * imp_kwh) * 1.19) < 0.02

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
