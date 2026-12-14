"""Tests of the sensor and binary_sensor platforms with fake runtime objects."""

from __future__ import annotations

import logging
from datetime import date, datetime, timedelta
from types import SimpleNamespace

import pytest
from homeassistant.components.binary_sensor import BinarySensorDeviceClass
from homeassistant.components.sensor import SensorDeviceClass, SensorStateClass
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity import EntityCategory
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import MockConfigEntry
from pytest_homeassistant_custom_component.common import MockEntityPlatform

from custom_components.opcom import binary_sensor as bs_platform
from custom_components.opcom import money, prices as prices_mod
from custom_components.opcom import sensor as sensor_platform
from custom_components.opcom.const import DOMAIN
from custom_components.opcom.models import PriceData, PriceDay
from custom_components.opcom.runtime import OpcomRuntime
from custom_components.opcom.settings import OpcomSettings

TODAY = date(2026, 3, 10)
PRICES_TODAY = [100.0 + i for i in range(96)]
PRICES_TOMORROW = [-5.0] + [200.0] * 94 + [300.0]
LOGGER = logging.getLogger(__name__)


class FakePrices(DataUpdateCoordinator[PriceData]):
    def __init__(self, hass, entry, data: PriceData) -> None:
        super().__init__(hass, LOGGER, config_entry=entry, name="fake_prices", update_interval=None)
        self.data = data
        self.price = 123.456

    @property
    def current_price(self):
        return self.price

    @property
    def current_price_kwh(self):
        return None if self.price is None else round(self.price / 1000, 4)

    @property
    def tomorrow_available(self) -> bool:
        return self.data.tomorrow is not None and bool(self.data.tomorrow.prices)

    @property
    def stats_today(self) -> dict:
        return prices_mod.day_stats(self.data.today)


class FakeController(DataUpdateCoordinator[dict]):
    def __init__(self, hass, entry, prices: FakePrices, data: dict) -> None:
        super().__init__(hass, LOGGER, config_entry=entry, name="fake_ctrl", update_interval=None)
        self.data = data
        self.prices = prices
        self.is_discharging = False
        self.is_charging = False

    def price_active(self, side: str):
        active = self.is_discharging if side == "discharge" else self.is_charging
        return self.prices.current_price if active else 0.0  # idle = 0, like the real controller


class FakeLedger:
    def __init__(self, settings: OpcomSettings) -> None:
        self.settings = settings
        self.listeners: list = []
        self.selected_day = TODAY
        # one raw day record with 4 closed slots (see money.py for the schema)
        self.raw = {"export_kwh": 10.0, "import_kwh": 4.0}

    def async_add_listener(self, cb):
        self.listeners.append(cb)
        return lambda: self.listeners.remove(cb)

    def notify(self) -> None:
        for cb in list(self.listeners):
            cb()

    def _taxes(self) -> money.Taxes:
        g = self.settings.get
        return money.Taxes(
            charge_extra=g("charge_extra_taxes"), charge_tva=g("charge_tva"),
            discharge_extra=g("discharge_extra_taxes"), discharge_tva=g("discharge_tva"),
        )

    def _rev_cost(self) -> tuple[float, float]:
        """Raw 1000 lei/MWh over 10 kWh export, 500 over 4 kWh import, then taxed."""
        t = self._taxes()
        rev = 10.0 * (1.0 + t.discharge_extra / 10.0) * (1 + t.discharge_tva / 100)
        cost = 2.0 * (1 + t.charge_tva / 100) + 4.0 * t.charge_extra * (1 + t.charge_tva / 100)
        return round(rev, 2), round(cost, 2)

    def today_energy(self):
        return (10.0, 4.0)

    def today_live(self):
        rev, cost = self._rev_cost()
        return (rev, cost, round(rev - cost, 2))

    def day_report(self, day):
        rev, cost = self._rev_cost()
        return {
            "day": day.isoformat(), "export_kwh": 10.0, "import_kwh": 4.0,
            "revenue": rev, "cost": cost, "net": round(rev - cost, 2), "slots_missing": 3,
        }

    def month_report(self, ym):
        rev, cost = self._rev_cost()
        return {
            "month": ym, "month_days_counted": 10, "month_export_kwh": 100.0,
            "month_import_kwh": 40.0, "month_revenue": rev * 10, "month_cost": cost * 10,
            "month_net": round((rev - cost) * 10, 2),
        }


def _schedule() -> dict:
    window = {"start": "10:00", "end": "11:00", "current": 50, "cutoff": 20}
    return {
        "timestamp": "2026-03-10T09:00:00+02:00",
        "cycle": "14:00 to 14:00 (+1d)",
        "current_soc": 55.0,
        "battery_voltage": 52.1,
        "discharge": {"status": "ok", "message": "m", "periods": [window, dict(window, start="12:00")],
                      "windows_count": 2},
        "charge": {"status": "disabled", "message": "Auto charge is off", "periods": []},
        "is_discharging": False,
        "is_charging": False,
    }


@pytest.fixture
async def setup(hass: HomeAssistant):
    entry = MockConfigEntry(domain=DOMAIN, data={"currency": "RON"}, entry_id="e1")
    entry.add_to_hass(hass)
    settings = OpcomSettings(hass, entry.entry_id)
    prices = FakePrices(
        hass,
        entry,
        PriceData(
            today=PriceDay(TODAY, PRICES_TODAY),
            tomorrow=PriceDay(TODAY + timedelta(days=1), PRICES_TOMORROW),
            last_status="NEW_DAY", last_fetch_ts=1_700_000_000.0,
            last_success_ts=1_700_000_000.0, feed_date=TODAY + timedelta(days=1),
        ),
    )
    controller = FakeController(hass, entry, prices, _schedule())
    ledger = FakeLedger(settings)
    entry.runtime_data = OpcomRuntime(
        settings=settings, prices=prices, controller=controller, ledger=ledger
    )

    sensors: list = []
    binaries: list = []
    await sensor_platform.async_setup_entry(hass, entry, lambda ents: sensors.extend(ents))
    await bs_platform.async_setup_entry(hass, entry, lambda ents: binaries.extend(ents))
    return SimpleNamespace(
        hass=hass, entry=entry, settings=settings, prices=prices, controller=controller,
        ledger=ledger, sensors={e.unique_id: e for e in sensors},
        binaries={e.unique_id: e for e in binaries}, sensor_list=sensors, binary_list=binaries,
    )


EXPECTED_SENSORS = {
    "opcom_prices", "opcom_current_price", "opcom_today_avg", "opcom_today_min",
    "opcom_today_max", "opcom_current_price_kwh", "opcom_tomorrow_min", "opcom_tomorrow_max",
    "opcom_fetch_status", "opcom_schedule", "opcom_discharged_slot", "opcom_charged_slot",
    "opcom_window_queue", "opcom_chart_day_label",
    "opcom_battery_export_today", "opcom_battery_import_today", "opcom_battery_revenue_today",
    "opcom_battery_cost_today", "opcom_battery_profit_today",
    "opcom_gross_money_export_kwh", "opcom_gross_money_import_kwh", "opcom_gross_money_revenue",
    "opcom_gross_money_cost", "opcom_gross_money_net", "opcom_gross_money_day_str",
    "opcom_gross_money_slots_missing", "opcom_gross_money_month_str",
    "opcom_gross_money_month_export_kwh", "opcom_gross_money_month_import_kwh",
    "opcom_gross_money_month_revenue", "opcom_gross_money_month_cost",
    "opcom_gross_money_month_net",
}
EXPECTED_BINARY = {
    "opcom_tomorrow_available", "opcom_is_discharging", "opcom_is_charging", "opcom_is_fetching",
}


def test_unique_ids_present_and_unique(setup) -> None:
    ids = [e.unique_id for e in setup.sensor_list]
    assert len(ids) == len(set(ids))
    assert set(ids) == EXPECTED_SENSORS
    bids = [e.unique_id for e in setup.binary_list]
    assert len(bids) == len(set(bids))
    assert set(bids) == EXPECTED_BINARY
    for e in (*setup.sensor_list, *setup.binary_list):
        assert e.name.startswith("OPCOM ")
        assert e.has_entity_name is False
        assert e.device_info["identifiers"] == {(DOMAIN, "e1")}
        assert e.device_info["name"] == "OPCOM"


def test_units_and_classes(setup) -> None:
    s = setup.sensors
    for key in ("opcom_current_price", "opcom_today_avg", "opcom_today_min", "opcom_today_max",
                "opcom_tomorrow_min", "opcom_tomorrow_max"):
        assert s[key].native_unit_of_measurement == "lei/MWh"
    assert s["opcom_current_price"].state_class == SensorStateClass.MEASUREMENT
    assert s["opcom_current_price_kwh"].native_unit_of_measurement == "lei/kWh"
    assert s["opcom_current_price_kwh"].state_class == SensorStateClass.MEASUREMENT
    assert s["opcom_today_avg"].name == "OPCOM Today Average"
    assert s["opcom_fetch_status"].entity_category == EntityCategory.DIAGNOSTIC
    for key in ("opcom_battery_export_today", "opcom_battery_import_today",
                "opcom_gross_money_export_kwh", "opcom_gross_money_import_kwh",
                "opcom_gross_money_month_export_kwh", "opcom_gross_money_month_import_kwh"):
        assert s[key].native_unit_of_measurement == "kWh"
        assert s[key].device_class == SensorDeviceClass.ENERGY
        assert s[key].state_class == SensorStateClass.TOTAL
    for key in ("opcom_battery_revenue_today", "opcom_battery_cost_today",
                "opcom_battery_profit_today"):
        assert s[key].native_unit_of_measurement == "lei"
        assert s[key].state_class == SensorStateClass.TOTAL
    for key in ("opcom_gross_money_revenue", "opcom_gross_money_cost", "opcom_gross_money_net",
                "opcom_gross_money_month_revenue", "opcom_gross_money_month_cost",
                "opcom_gross_money_month_net"):
        assert s[key].native_unit_of_measurement == "RON"
    assert s["opcom_gross_money_day_str"].name == "OPCOM Gross Money Day"
    assert s["opcom_gross_money_month_str"].name == "OPCOM Gross Money Month"
    assert s["opcom_discharged_slot"].icon == "mdi:battery-arrow-down"
    assert s["opcom_charged_slot"].icon == "mdi:battery-arrow-up"


def test_currency_follows_config(hass: HomeAssistant, setup) -> None:
    entry = MockConfigEntry(domain=DOMAIN, data={"currency": "RON"}, options={"currency": "EUR"})
    entry.runtime_data = setup.entry.runtime_data
    ent = sensor_platform.OpcomPushSensor(
        entry, next(d for d in sensor_platform.SENSORS if d.key == "opcom_gross_money_net")
    )
    assert ent.native_unit_of_measurement == "EUR"


def test_price_states(setup) -> None:
    s = setup.sensors
    assert s["opcom_prices"].native_value == TODAY.isoformat()
    assert s["opcom_current_price"].native_value == 123.46
    assert s["opcom_current_price_kwh"].native_value == 0.1235
    assert s["opcom_today_min"].native_value == 100.0
    assert s["opcom_today_max"].native_value == 195.0
    assert s["opcom_today_avg"].native_value == round(sum(PRICES_TODAY) / 96, 2)
    assert s["opcom_tomorrow_min"].native_value == -5.0
    assert s["opcom_tomorrow_max"].native_value == 300.0
    assert s["opcom_fetch_status"].native_value == "NEW_DAY"
    attrs = s["opcom_fetch_status"].extra_state_attributes
    assert attrs["fetching"] is False
    assert attrs["feed_date"] == "2026-03-11"
    assert attrs["last_success"].startswith("2023-11-14T22:13:20")
    assert attrs["last_fetch"] == attrs["last_success"]


def test_prices_attributes(setup) -> None:
    attrs = setup.sensors["opcom_prices"].extra_state_attributes
    assert attrs["today_prices"] == PRICES_TODAY
    assert attrs["tomorrow_prices"] == PRICES_TOMORROW
    today = dt_util.now().date()
    assert attrs["today_date"] == today.isoformat()
    assert attrs["tomorrow_date"] == (today + timedelta(days=1)).isoformat()
    assert len(attrs["apex_today"]) == 96
    assert attrs["apex_today"][0][1] == 100.0
    assert attrs["apex_today"] == prices_mod.to_apex_series(setup.prices.data.today)
    assert len(attrs["apex_tomorrow"]) == 96


def test_price_states_without_data(setup) -> None:
    setup.prices.data = PriceData()
    setup.prices.price = None
    s = setup.sensors
    for key in ("opcom_prices", "opcom_current_price", "opcom_current_price_kwh",
                "opcom_today_avg", "opcom_today_min", "opcom_today_max",
                "opcom_tomorrow_min", "opcom_tomorrow_max"):
        assert s[key].native_value is None, key
    attrs = s["opcom_prices"].extra_state_attributes
    assert attrs["today_prices"] == [] and attrs["tomorrow_prices"] == []
    assert attrs["apex_today"] == [] and attrs["apex_tomorrow"] == []
    assert s["opcom_fetch_status"].native_value == "INIT"
    assert s["opcom_fetch_status"].extra_state_attributes["last_success"] is None
    assert setup.binaries["opcom_tomorrow_available"].is_on is False


def test_entities_survive_data_none(setup) -> None:
    setup.prices.data = None
    setup.controller.data = None
    for e in setup.sensor_list:
        if e.entity_description.source in ("prices", "controller"):
            e.native_value
            e.extra_state_attributes
    assert setup.sensors["opcom_current_price"].native_value is None
    assert setup.sensors["opcom_schedule"].native_value is None
    assert setup.sensors["opcom_window_queue"].native_value == "D:0 C:0"
    assert setup.binaries["opcom_is_fetching"].is_on is None


def test_schedule_attributes(setup) -> None:
    sched = setup.sensors["opcom_schedule"]
    assert sched.native_value == "2026-03-10T09:00:00+02:00"
    attrs = sched.extra_state_attributes
    assert set(attrs) == {"timestamp", "cycle", "current_soc", "battery_voltage", "discharge", "charge"}
    assert attrs["current_soc"] == 55.0
    assert attrs["discharge"]["periods"][0]["start"] == "10:00"
    assert attrs["charge"]["status"] == "disabled"


def test_window_queue(setup) -> None:
    q = setup.sensors["opcom_window_queue"]
    assert q.native_value == "D:2 C:0"
    attrs = q.extra_state_attributes
    assert len(attrs["discharge_windows"]) == 2
    assert attrs["charge_windows"] == []
    assert attrs["discharge_next_window"]["start"] == "10:00"
    assert attrs["charge_next_window"] == {}


def test_slot_sensors(setup) -> None:
    dis, chg = setup.sensors["opcom_discharged_slot"], setup.sensors["opcom_charged_slot"]
    assert dis.native_value == 0 and chg.native_value == 0
    assert dis.state_class == SensorStateClass.MEASUREMENT
    # inactive -> 0 (an idle value above the axis origin would draw a block)
    assert dis.extra_state_attributes == {"price_active": 0}
    setup.controller.is_discharging = True
    assert dis.native_value == 1
    assert dis.extra_state_attributes == {"price_active": 123.456}
    assert chg.native_value == 0
    assert chg.extra_state_attributes == {"price_active": 0}
    setup.controller.is_charging = True
    assert chg.native_value == 1


def test_chart_day_label(setup, freezer) -> None:
    freezer.move_to("2026-03-10 12:00:00+00:00")
    label = setup.sensors["opcom_chart_day_label"]
    assert label.native_value == "Today"
    setup.settings._values["chart_day_offset"] = -1.0
    assert label.native_value == "Yesterday"
    setup.settings._values["chart_day_offset"] = -3.0
    expected = (dt_util.now() + timedelta(days=-3)).strftime("%a %d %b")
    assert label.native_value == expected == "Sat 07 Mar"


def test_live_money_with_taxes(setup) -> None:
    s = setup.sensors
    assert s["opcom_battery_export_today"].native_value == 10.0
    assert s["opcom_battery_import_today"].native_value == 4.0
    assert s["opcom_battery_revenue_today"].native_value == 10.0
    assert s["opcom_battery_cost_today"].native_value == 2.0
    assert s["opcom_battery_profit_today"].native_value == 8.0
    # discharge taxes only raise revenue; charge taxes only cost
    setup.settings._values["discharge_tva"] = 19.0
    setup.settings._values["charge_extra_taxes"] = 0.5
    assert s["opcom_battery_revenue_today"].native_value == 11.9
    assert s["opcom_battery_cost_today"].native_value == 4.0
    assert s["opcom_battery_profit_today"].native_value == 7.9


def test_gross_money_day_and_month(setup) -> None:
    s = setup.sensors
    assert s["opcom_gross_money_day_str"].native_value == "2026-03-10"
    assert s["opcom_gross_money_export_kwh"].native_value == 10.0
    assert s["opcom_gross_money_import_kwh"].native_value == 4.0
    assert s["opcom_gross_money_revenue"].native_value == 10.0
    assert s["opcom_gross_money_cost"].native_value == 2.0
    assert s["opcom_gross_money_net"].native_value == 8.0
    assert s["opcom_gross_money_slots_missing"].native_value == 3
    month = s["opcom_gross_money_month_str"]
    assert month.native_value == "2026-03"
    assert month.extra_state_attributes == {"days_counted": 10}
    assert s["opcom_gross_money_month_export_kwh"].native_value == 100.0
    assert s["opcom_gross_money_month_net"].native_value == 80.0
    # selecting another month moves the month sensors
    setup.ledger.selected_day = date(2026, 1, 20)
    assert month.native_value == "2026-01"


def test_month_last_reset(setup) -> None:
    for key in ("opcom_gross_money_month_export_kwh", "opcom_gross_money_month_import_kwh",
                "opcom_gross_money_month_revenue", "opcom_gross_money_month_cost",
                "opcom_gross_money_month_net"):
        e = setup.sensors[key]
        assert e.state_class == SensorStateClass.TOTAL
        lr = e.last_reset
        assert lr == dt_util.start_of_local_day(date(2026, 3, 1))
        assert (lr.day, lr.hour, lr.minute) == (1, 0, 0)
    setup.ledger.selected_day = date(2026, 1, 20)
    assert setup.sensors["opcom_gross_money_month_cost"].last_reset == dt_util.start_of_local_day(
        date(2026, 1, 1)
    )
    # day sensors have no last_reset
    assert setup.sensors["opcom_gross_money_revenue"].last_reset is None


def test_binary_sensors(setup) -> None:
    b = setup.binaries
    assert b["opcom_tomorrow_available"].is_on is True
    assert b["opcom_is_discharging"].is_on is False
    assert b["opcom_is_charging"].is_on is False
    assert b["opcom_is_discharging"].device_class == BinarySensorDeviceClass.RUNNING
    assert b["opcom_is_charging"].device_class == BinarySensorDeviceClass.RUNNING
    assert b["opcom_is_fetching"].device_class == BinarySensorDeviceClass.RUNNING
    assert b["opcom_is_fetching"].entity_category == EntityCategory.DIAGNOSTIC
    assert b["opcom_is_fetching"].is_on is False
    setup.controller.is_discharging = True
    setup.prices.data.fetching = True
    setup.prices.data.tomorrow = None
    assert b["opcom_is_discharging"].is_on is True
    assert b["opcom_is_fetching"].is_on is True
    assert b["opcom_tomorrow_available"].is_on is False


def test_unrecorded_attributes(setup) -> None:
    unrecorded = sensor_platform.OpcomCoordinatorSensor._unrecorded_attributes
    assert {"today_prices", "tomorrow_prices", "apex_today", "apex_tomorrow",
            "discharge", "charge", "discharge_windows", "charge_windows",
            "discharge_next_window", "charge_next_window"} <= unrecorded
    assert sensor_platform.OpcomPushSensor._unrecorded_attributes >= unrecorded
    # HA merges it into the class-level combined set used by the recorder
    prices = setup.sensors["opcom_prices"]
    assert "today_prices" in prices._Entity__combined_unrecorded_attributes
    # small/needed attributes stay recorded
    assert "price_active" not in unrecorded
    assert "days_counted" not in unrecorded


async def test_live_entities_update_on_events(setup) -> None:
    """Entities added to hass write state on coordinator / ledger / settings pushes."""
    hass = setup.hass
    platform = MockEntityPlatform(hass, domain="sensor", platform_name=DOMAIN)
    await platform.async_add_entities(setup.sensor_list)
    bplatform = MockEntityPlatform(hass, domain="binary_sensor", platform_name=DOMAIN)
    await bplatform.async_add_entities(setup.binary_list)
    await hass.async_block_till_done()

    assert hass.states.get("sensor.opcom_current_price").state == "123.46"
    assert hass.states.get("sensor.opcom_prices").attributes["today_prices"] == PRICES_TODAY
    assert hass.states.get("sensor.opcom_gross_money_net").attributes["unit_of_measurement"] == "RON"
    assert hass.states.get("sensor.opcom_gross_money_month_net").attributes["last_reset"]
    assert hass.states.get("sensor.opcom_fetch_status").state == "NEW_DAY"
    assert hass.states.get("binary_sensor.opcom_tomorrow_available").state == "on"
    assert hass.states.get("binary_sensor.opcom_is_discharging").state == "off"

    # coordinator push
    setup.prices.price = 200.0
    setup.controller.is_discharging = True
    setup.prices.async_update_listeners()
    setup.controller.async_update_listeners()
    await hass.async_block_till_done()
    assert hass.states.get("sensor.opcom_current_price").state == "200.0"
    assert hass.states.get("sensor.opcom_discharged_slot").state == "1"
    assert hass.states.get("binary_sensor.opcom_is_discharging").state == "on"

    # ledger push (taxes change revenue)
    setup.settings._values["discharge_tva"] = 19.0
    setup.ledger.notify()
    await hass.async_block_till_done()
    assert hass.states.get("sensor.opcom_battery_revenue_today").state == "11.9"

    # chart label follows the setting listener
    assert hass.states.get("sensor.opcom_chart_day_label").state == "Today"
    await setup.settings.async_set("chart_day_offset", -1)
    await hass.async_block_till_done()
    assert hass.states.get("sensor.opcom_chart_day_label").state == "Yesterday"

    # removing entities unsubscribes the listeners
    await platform.async_reset()
    assert setup.ledger.listeners == []
