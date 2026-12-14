"""Config flow, options flow and setup/unload tests."""

from __future__ import annotations

import sys
import types
from datetime import date
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from homeassistant import config_entries
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType

from custom_components.opcom import get_conf
from custom_components.opcom.const import (
    CONF_BRAND,
    CONF_CURRENCY,
    CONF_DEVICE,
    CONF_GRID_POWER_ENTITIES,
    CONF_INVERT_GRID_SIGN,
    DOMAIN,
    PLATFORMS,
)

SETUP = "custom_components.opcom.async_setup_entry"


def _soc(hass: HomeAssistant, device: str, grid: bool = True) -> None:
    hass.states.async_set(f"sensor.{device}_battery_soc", "50")
    if grid:
        hass.states.async_set(f"sensor.{device}_grid_power_net", "0")


async def _to_device(hass: HomeAssistant, brand: str = "Solis"):
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"
    return await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_BRAND: brand}
    )


def _device_options(result) -> list[str]:
    schema = result["data_schema"].schema
    for key, sel in schema.items():
        if key == CONF_DEVICE:
            return [o["value"] if isinstance(o, dict) else o for o in sel.config["options"]]
    raise AssertionError("no device field")


def _grid_default(result) -> list[str]:
    for key in result["data_schema"].schema:
        if key == CONF_GRID_POWER_ENTITIES:
            return key.default()
    raise AssertionError("no grid field")


async def test_happy_path(hass: HomeAssistant) -> None:
    _soc(hass, "solis_s6_eh3p_master")
    hass.states.async_set("sensor.other_battery_soc", "1")  # other brand: ignored
    hass.states.async_set("sensor.deye_x_battery_soc", "1")  # other brand: ignored

    result = await _to_device(hass)
    assert result["step_id"] == "device"
    assert _device_options(result) == ["solis_s6_eh3p_master"]
    assert result["description_placeholders"]["hint"] == ""

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_DEVICE: "solis_s6_eh3p_master"}
    )
    assert result["step_id"] == "grid"
    assert _grid_default(result) == ["sensor.solis_s6_eh3p_master_grid_power_net"]

    with patch(SETUP, return_value=True) as setup:
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {
                CONF_GRID_POWER_ENTITIES: ["sensor.solis_s6_eh3p_master_grid_power_net"],
                CONF_INVERT_GRID_SIGN: True,
                CONF_CURRENCY: "EUR",
            },
        )
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "OPCOM"
    assert result["data"] == {
        CONF_BRAND: "Solis",
        CONF_DEVICE: "solis_s6_eh3p_master",
        CONF_GRID_POWER_ENTITIES: ["sensor.solis_s6_eh3p_master_grid_power_net"],
        CONF_INVERT_GRID_SIGN: True,
        CONF_CURRENCY: "EUR",
    }
    assert result["result"].unique_id == DOMAIN
    assert len(setup.mock_calls) == 1


async def test_deye_discovery_uses_brand_prefixes(hass: HomeAssistant) -> None:
    _soc(hass, "solis_a")
    _soc(hass, "sunsynk_b")
    _soc(hass, "deye_c")
    result = await _to_device(hass, "Deye")
    assert _device_options(result) == ["deye_c", "sunsynk_b"]


async def test_no_devices_allows_custom_value(hass: HomeAssistant) -> None:
    result = await _to_device(hass)
    assert result["step_id"] == "device"
    assert _device_options(result) == []
    assert result["description_placeholders"]["hint"]  # non-blocking hint shown
    assert not result["errors"]

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_DEVICE: "solis_typed_by_hand"}
    )
    assert result["step_id"] == "grid"
    assert _grid_default(result) == []

    hass.states.async_set("sensor.my_meter", "1")
    with patch(SETUP, return_value=True):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {
                CONF_GRID_POWER_ENTITIES: ["sensor.my_meter"],
                CONF_INVERT_GRID_SIGN: False,
                CONF_CURRENCY: "RON",
            },
        )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"][CONF_DEVICE] == "solis_typed_by_hand"


async def test_single_instance(hass: HomeAssistant) -> None:
    MockConfigEntry(domain=DOMAIN, unique_id=DOMAIN, data={}).add_to_hass(hass)
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "single_instance_allowed"


async def test_grid_requires_at_least_one_entity(hass: HomeAssistant) -> None:
    result = await _to_device(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_DEVICE: "solis_x"}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            CONF_GRID_POWER_ENTITIES: [],
            CONF_INVERT_GRID_SIGN: False,
            CONF_CURRENCY: "RON",
        },
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "grid"
    assert result["errors"] == {CONF_GRID_POWER_ENTITIES: "no_grid_entity"}


@pytest.mark.parametrize("picked", ["master", "slave"])
async def test_legacy_dual_defaults(hass: HomeAssistant, picked: str) -> None:
    _soc(hass, "solis_s6_eh3p_master")
    _soc(hass, "solis_s6_eh3p_slave")
    result = await _to_device(hass)
    assert _device_options(result) == [
        "solis_s6_eh3p_master",
        "solis_s6_eh3p_slave",
    ]
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_DEVICE: f"solis_s6_eh3p_{picked}"}
    )
    default = _grid_default(result)
    assert sorted(default) == [
        "sensor.solis_s6_eh3p_master_grid_power_net",
        "sensor.solis_s6_eh3p_slave_grid_power_net",
    ]
    assert default[0] == f"sensor.solis_s6_eh3p_{picked}_grid_power_net"


async def test_sibling_without_entity_not_defaulted(hass: HomeAssistant) -> None:
    _soc(hass, "solis_s6_eh3p_master")
    result = await _to_device(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_DEVICE: "solis_s6_eh3p_master"}
    )
    assert _grid_default(result) == ["sensor.solis_s6_eh3p_master_grid_power_net"]


def _entry(**kw) -> MockConfigEntry:
    return MockConfigEntry(
        domain=DOMAIN,
        unique_id=DOMAIN,
        title="OPCOM",
        data={
            CONF_BRAND: "Solis",
            CONF_DEVICE: "solis_s6_eh3p_master",
            CONF_GRID_POWER_ENTITIES: ["sensor.a"],
            CONF_INVERT_GRID_SIGN: False,
            CONF_CURRENCY: "RON",
        },
        **kw,
    )


def test_get_conf_options_override_data() -> None:
    entry = _entry(options={CONF_CURRENCY: "EUR"})
    assert get_conf(entry, CONF_CURRENCY, "X") == "EUR"
    assert get_conf(entry, CONF_BRAND) == "Solis"
    assert get_conf(entry, "missing", 5) == 5


async def test_options_flow(hass: HomeAssistant) -> None:
    entry = _entry()
    entry.add_to_hass(hass)
    with patch(SETUP, return_value=True):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    # reload listener registered by async_setup_entry (patched here), so
    # no reload is expected; verify the saved options only.
    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "init"
    assert _grid_default(result) == ["sensor.a"]

    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        {
            CONF_GRID_POWER_ENTITIES: ["sensor.a", "sensor.b"],
            CONF_INVERT_GRID_SIGN: True,
            CONF_CURRENCY: " EUR ",
        },
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert entry.options == {
        CONF_GRID_POWER_ENTITIES: ["sensor.a", "sensor.b"],
        CONF_INVERT_GRID_SIGN: True,
        CONF_CURRENCY: "EUR",
    }
    assert get_conf(entry, CONF_GRID_POWER_ENTITIES) == ["sensor.a", "sensor.b"]
    assert entry.data[CONF_GRID_POWER_ENTITIES] == ["sensor.a"]


async def test_options_flow_requires_grid(hass: HomeAssistant) -> None:
    entry = _entry()
    entry.add_to_hass(hass)
    with patch(SETUP, return_value=True):
        await hass.config_entries.async_setup(entry.entry_id)
    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        {
            CONF_GRID_POWER_ENTITIES: [],
            CONF_INVERT_GRID_SIGN: False,
            CONF_CURRENCY: "RON",
        },
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {CONF_GRID_POWER_ENTITIES: "no_grid_entity"}


async def test_reconfigure(hass: HomeAssistant) -> None:
    _soc(hass, "deye_inv")
    entry = _entry(options={CONF_DEVICE: "stale"})
    entry.add_to_hass(hass)
    with patch(SETUP, return_value=True), patch(
        "homeassistant.config_entries.ConfigEntries.async_schedule_reload"
    ):
        result = await entry.start_reconfigure_flow(hass)
        assert result["type"] is FlowResultType.FORM
        assert result["step_id"] == "reconfigure"
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_BRAND: "Deye"}
        )
        assert result["step_id"] == "device"
        assert _device_options(result) == ["deye_inv"]
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_DEVICE: "deye_inv"}
        )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert entry.data[CONF_BRAND] == "Deye"
    assert entry.data[CONF_DEVICE] == "deye_inv"
    assert get_conf(entry, CONF_DEVICE) == "deye_inv"
    assert entry.data[CONF_GRID_POWER_ENTITIES] == ["sensor.a"]  # untouched


# ---- setup / unload with fake collaborators ---------------------------------


class _FakeSettings:
    def __init__(self, hass, entry_id):
        self.flushed = False

    async def async_load(self):
        pass

    async def async_flush(self):
        self.flushed = True


class _FakePrices:
    def __init__(self, hass, entry, settings, session=None):
        self.loaded = False
        self.fetched = 0
        self.shutdown = False

    async def async_load(self):
        self.loaded = True

    async def async_config_entry_first_refresh(self):
        assert self.loaded  # load happens before first refresh

    async def async_force_fetch(self):
        self.fetched += 1

    async def async_shutdown(self):
        self.shutdown = True


class _FakeController:
    def __init__(self, hass, entry, settings, prices):
        self.started = self.stopped = False
        self.recalcs: list[bool] = []

    async def async_start(self):
        self.started = True

    async def async_stop(self):
        self.stopped = True

    async def async_recalculate(self, manual=False):
        self.recalcs.append(manual)


class _FakeLedger:
    def __init__(self, hass, entry, settings, prices):
        self.started = self.stopped = self.loaded = False
        self.backfilled: list[int] = []
        self.reports: list[date] = []

    async def async_load(self):
        self.loaded = True

    async def async_start(self):
        assert self.loaded
        self.started = True

    async def async_stop(self):
        self.stopped = True

    def day_report(self, day):
        self.reports.append(day)
        return {"day": day.isoformat(), "profit": 1.5}

    async def async_backfill(self, days):
        self.backfilled.append(days)


@pytest.fixture
def fakes(monkeypatch):
    """Inject fake sibling modules and settings class."""
    mods = {
        "coordinator": ("OpcomPriceCoordinator", _FakePrices),
        "controller": ("OpcomController", _FakeController),
        "ledger": ("OpcomLedger", _FakeLedger),
    }
    for name, (attr, cls) in mods.items():
        stub = types.ModuleType(f"custom_components.opcom.{name}")
        setattr(stub, attr, cls)
        monkeypatch.setitem(sys.modules, f"custom_components.opcom.{name}", stub)
    import custom_components.opcom.settings as settings_mod

    monkeypatch.setattr(settings_mod, "OpcomSettings", _FakeSettings)


async def test_setup_unload_and_services(hass: HomeAssistant, fakes) -> None:
    entry = _entry()
    entry.add_to_hass(hass)
    forward = AsyncMock()
    unload = AsyncMock(return_value=True)
    with patch.object(
        hass.config_entries, "async_forward_entry_setups", forward
    ), patch.object(hass.config_entries, "async_unload_platforms", unload):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        assert entry.state is ConfigEntryState.LOADED
        forward.assert_awaited_once_with(entry, PLATFORMS)

        rt = entry.runtime_data
        assert rt.prices.loaded and rt.controller.started and rt.ledger.started
        # update listener registered
        assert len(entry.update_listeners) == 1

        for svc in ("recalculate", "fetch_now", "get_day_report", "backfill"):
            assert hass.services.has_service(DOMAIN, svc)

        await hass.services.async_call(DOMAIN, "recalculate", blocking=True)
        assert rt.controller.recalcs == [True]
        await hass.services.async_call(DOMAIN, "fetch_now", blocking=True)
        assert rt.prices.fetched == 1
        await hass.services.async_call(DOMAIN, "backfill", {"days": 4}, blocking=True)
        assert rt.ledger.backfilled == [4]
        with pytest.raises(Exception):
            await hass.services.async_call(DOMAIN, "backfill", {"days": 11}, blocking=True)
        resp = await hass.services.async_call(
            DOMAIN,
            "get_day_report",
            {"date": "2026-01-31"},
            blocking=True,
            return_response=True,
        )
        assert resp == {"day": "2026-01-31", "profit": 1.5}
        assert rt.ledger.reports == [date(2026, 1, 31)]
        resp = await hass.services.async_call(
            DOMAIN, "get_day_report", {}, blocking=True, return_response=True
        )
        assert len(rt.ledger.reports) == 2  # defaulted to today

        # options change -> reload via update listener
        with patch.object(
            hass.config_entries, "async_reload", AsyncMock()
        ) as reload_mock:
            hass.config_entries.async_update_entry(
                entry, options={CONF_CURRENCY: "EUR"}
            )
            await hass.async_block_till_done()
            reload_mock.assert_awaited_once_with(entry.entry_id)

        assert await hass.config_entries.async_unload(entry.entry_id)
        await hass.async_block_till_done()
        assert entry.state is ConfigEntryState.NOT_LOADED
        assert rt.controller.stopped and rt.ledger.stopped
        assert rt.prices.shutdown and rt.settings.flushed
        unload.assert_awaited_once_with(entry, PLATFORMS)


async def test_services_fail_without_entry(hass: HomeAssistant) -> None:
    from custom_components.opcom import async_setup

    assert await async_setup(hass, {})
    with pytest.raises(Exception):
        await hass.services.async_call(DOMAIN, "fetch_now", blocking=True)
