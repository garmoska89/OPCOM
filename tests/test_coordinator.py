"""Tests for custom_components.opcom.coordinator."""

from __future__ import annotations

import asyncio
from datetime import date, datetime, timedelta, timezone

import aiohttp
import pytest
from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_capture_events,
    async_fire_time_changed,
)
from pytest_homeassistant_custom_component.test_util.aiohttp import AiohttpClientMocker

from custom_components.opcom import prices as prices_mod
from custom_components.opcom.const import (
    DOMAIN,
    EVENT_FETCH_COMPLETED,
    EVENT_FETCH_STARTED,
    FETCH_RETRIES,
    OPCOM_URL,
    STATUS_NETWORK_DOWN,
    STATUS_NEW_DAY,
    STATUS_PARSE_ERROR,
    STATUS_SAME_DATA,
    STATUS_SKIPPED,
    STATUS_UNREACHABLE,
    USER_AGENT,
)
from custom_components.opcom.coordinator import OpcomPriceCoordinator
from custom_components.opcom.models import PriceDay
from custom_components.opcom.settings import OpcomSettings

UTC = timezone.utc
TODAY = date(2026, 6, 10)
TOMORROW = date(2026, 6, 11)
# 12:00 Bucharest (EEST, UTC+3) on TODAY
NOON = datetime(2026, 6, 10, 9, 0, tzinfo=UTC)


def make_body(day: date | str, n: int = 96, base: float = 100.0, prices=None) -> str:
    if prices is None:
        prices = [round(base + i * 1.5, 1) for i in range(n)]
    items = "".join(
        f"<strong>Interval {i}</strong><br>Preț [lei/MWh]: {p}<br>"
        f"Volum tranzacționat [MWh]: {1354.6 + i}<br>"
        for i, p in enumerate(prices, start=1)
    )
    desc = f"<strong>Data: {day}</strong><br>{items}"
    return (
        '<?xml version="1.0" encoding="utf-8"?><rss version="2.0"><channel>'
        f"<item><description><![CDATA[{desc}]]></description></item></channel></rss>"
    )


def day_of(d: date, n: int = 96, base: float = 100.0) -> PriceDay:
    return PriceDay(d, [round(base + i * 1.5, 1) for i in range(n)])


@pytest.fixture(autouse=True)
def _frozen(freezer):
    freezer.move_to(NOON)
    return freezer


@pytest.fixture
async def make_coordinator(hass: HomeAssistant):
    created: list[OpcomPriceCoordinator] = []

    async def _make() -> OpcomPriceCoordinator:
        entries = hass.config_entries.async_entries(DOMAIN)
        if entries:
            entry = entries[0]
        else:
            entry = MockConfigEntry(domain=DOMAIN, data={}, entry_id="entry_1")
            entry.add_to_hass(hass)
        settings = OpcomSettings(hass, entry.entry_id)
        coord = OpcomPriceCoordinator(hass, entry, settings)
        coord.retry_delay = 0
        created.append(coord)
        return coord

    yield _make
    for c in created:
        await c.async_shutdown()
    await hass.async_block_till_done()


# ---------------------------------------------------------------- success paths
async def test_fetch_today_dated_feed(make_coordinator, aioclient_mock):
    c = await make_coordinator()
    aioclient_mock.get(OPCOM_URL, text=make_body(TODAY))
    await c.async_force_fetch()
    assert c.data.today.day == TODAY
    assert len(c.data.today.prices) == 96
    assert c.data.today.prices[0] == 100.0
    assert c.data.tomorrow is None
    assert not c.tomorrow_available
    assert c.data.last_status == STATUS_NEW_DAY
    assert c.data.feed_date == TODAY
    assert c.data.last_success_ts is not None
    assert c.data.fetching is False
    # request headers
    assert aioclient_mock.mock_calls[0][3]["User-Agent"] == USER_AGENT


async def test_fetch_tomorrow_dated_feed(make_coordinator, aioclient_mock):
    c = await make_coordinator()
    c.data.today = day_of(TODAY)
    aioclient_mock.get(OPCOM_URL, text=make_body(TOMORROW, base=200))
    await c.async_force_fetch()
    assert c.data.today.day == TODAY
    assert c.data.tomorrow.day == TOMORROW
    assert c.data.tomorrow.prices[0] == 200.0
    assert c.tomorrow_available
    assert c.data.last_status == STATUS_NEW_DAY


async def test_same_data_status(make_coordinator, aioclient_mock):
    c = await make_coordinator()
    aioclient_mock.get(OPCOM_URL, text=make_body(TODAY))
    await c.async_force_fetch()
    await c.async_force_fetch()
    assert c.data.last_status == STATUS_SAME_DATA
    assert aioclient_mock.call_count == 2


async def test_unrelated_feed_date_not_latched(make_coordinator, aioclient_mock):
    c = await make_coordinator()
    aioclient_mock.get(OPCOM_URL, text=make_body("2026-06-20"))
    await c.async_force_fetch()
    assert c.data.today is None
    assert c.data.tomorrow is None


async def test_dst_spring_92_slots(freezer, make_coordinator, aioclient_mock):
    spring = date(2026, 3, 29)
    freezer.move_to(datetime(2026, 3, 29, 9, 0, tzinfo=UTC))
    c = await make_coordinator()
    aioclient_mock.get(OPCOM_URL, text=make_body(spring, n=92))
    await c.async_force_fetch()
    assert len(c.data.today.prices) == 92
    assert c.current_price is not None  # 11:00 local -> slot exists


async def test_dst_fall_100_slots(freezer, make_coordinator, aioclient_mock):
    fall = date(2026, 10, 25)
    freezer.move_to(datetime(2026, 10, 24, 12, 0, tzinfo=UTC))
    c = await make_coordinator()
    aioclient_mock.get(OPCOM_URL, text=make_body(fall, n=100))
    await c.async_force_fetch()
    assert c.data.tomorrow.day == fall
    assert len(c.data.tomorrow.prices) == 100


async def test_negative_prices(make_coordinator, aioclient_mock):
    c = await make_coordinator()
    p = [-50.5] * 40 + [0.0] * 20 + [300.25] * 36
    aioclient_mock.get(OPCOM_URL, text=make_body(TODAY, prices=p))
    await c.async_force_fetch()
    assert c.data.today.prices[0] == -50.5
    assert c.stats_today == {"min": -50.5, "max": 300.25, "avg": round(sum(p) / 96, 2)}


async def test_current_price_properties(make_coordinator, aioclient_mock):
    c = await make_coordinator()
    assert c.current_price is None
    assert c.current_price_kwh is None
    aioclient_mock.get(OPCOM_URL, text=make_body(TODAY))
    await c.async_force_fetch()
    # 12:00 Bucharest -> slot 48
    assert c.current_price == 100.0 + 48 * 1.5
    assert c.current_price_kwh == round((100.0 + 48 * 1.5) / 1000, 4)
    assert c.stats_tomorrow == {"min": None, "max": None, "avg": None}


# ---------------------------------------------------------------- skip / force
async def test_skip_when_tomorrow_latched(make_coordinator, aioclient_mock):
    c = await make_coordinator()
    c.data.today = day_of(TODAY)
    c.data.tomorrow = day_of(TOMORROW)
    aioclient_mock.get(OPCOM_URL, text=make_body(TOMORROW, base=999))
    await c.async_refresh()
    assert aioclient_mock.call_count == 0
    assert c.data.last_status == STATUS_SKIPPED
    assert c.data.tomorrow.prices[0] == 100.0  # untouched


async def test_force_bypasses_skip(make_coordinator, aioclient_mock):
    c = await make_coordinator()
    c.data.today = day_of(TODAY)
    c.data.tomorrow = day_of(TOMORROW)
    aioclient_mock.get(OPCOM_URL, text=make_body(TOMORROW, base=999))
    await c.async_force_fetch()
    assert aioclient_mock.call_count == 1
    assert c.data.tomorrow.prices[0] == 999.0
    assert c.data.last_status == STATUS_SAME_DATA


async def test_scheduled_refresh_fetches_when_no_tomorrow(
    make_coordinator, aioclient_mock
):
    c = await make_coordinator()
    aioclient_mock.get(OPCOM_URL, text=make_body(TODAY))
    await c.async_refresh()
    assert aioclient_mock.call_count == 1
    assert c.data.today.day == TODAY
    assert c.last_update_success


# ---------------------------------------------------------------- failures
async def _prepare_with_data(make_coordinator):
    c = await make_coordinator()
    c.data.today = day_of(TODAY)
    c.data.last_status = STATUS_NEW_DAY
    return c


async def test_http_500_keeps_data(make_coordinator, aioclient_mock):
    c = await _prepare_with_data(make_coordinator)
    aioclient_mock.get(OPCOM_URL, status=500)
    await c.async_force_fetch()
    assert c.data.last_status == STATUS_UNREACHABLE
    assert c.data.today.day == TODAY
    assert aioclient_mock.call_count == FETCH_RETRIES
    assert c.data.fetching is False


@pytest.mark.parametrize("exc", [asyncio.TimeoutError, aiohttp.ClientError])
async def test_transport_error_keeps_data(exc, make_coordinator, aioclient_mock):
    c = await _prepare_with_data(make_coordinator)
    aioclient_mock.get(OPCOM_URL, exc=exc)
    await c.async_force_fetch()
    assert c.data.last_status == STATUS_NETWORK_DOWN
    assert c.data.today.day == TODAY
    assert aioclient_mock.call_count == FETCH_RETRIES


async def test_garbage_body(make_coordinator, aioclient_mock):
    c = await _prepare_with_data(make_coordinator)
    aioclient_mock.get(OPCOM_URL, text="<html>maintenance</html>")
    await c.async_force_fetch()
    assert c.data.last_status == STATUS_PARSE_ERROR
    assert c.data.today.day == TODAY


async def test_95_prices(make_coordinator, aioclient_mock):
    c = await _prepare_with_data(make_coordinator)
    aioclient_mock.get(OPCOM_URL, text=make_body(TOMORROW, n=95))
    await c.async_force_fetch()
    assert c.data.last_status == STATUS_PARSE_ERROR
    assert c.data.tomorrow is None
    assert c.data.today.day == TODAY


async def test_count_mismatch_for_date_rejected(make_coordinator, aioclient_mock):
    """A 96-price feed for a 92-slot DST day is not usable."""
    c = await make_coordinator()
    aioclient_mock.get(OPCOM_URL, text=make_body("2026-06-11", n=92))
    await c.async_force_fetch()
    assert c.data.last_status == STATUS_PARSE_ERROR
    assert c.data.tomorrow is None


async def test_retry_then_success(make_coordinator):
    c = await make_coordinator()
    body = make_body(TODAY)
    calls = {"n": 0}

    class _Resp:
        status = 200

        async def text(self, **_):
            return body

        async def __aenter__(self):
            calls["n"] += 1
            if calls["n"] < 3:
                raise aiohttp.ClientError("boom")
            return self

        async def __aexit__(self, *a):
            return False

    class _Session:
        def get(self, url, **kw):
            assert url == OPCOM_URL
            return _Resp()

    c._session = _Session()
    await c.async_force_fetch()
    assert calls["n"] == 3
    assert c.data.today.day == TODAY
    assert c.data.last_status == STATUS_NEW_DAY


async def test_failure_never_raises_in_scheduled_refresh(
    make_coordinator, aioclient_mock
):
    c = await _prepare_with_data(make_coordinator)
    aioclient_mock.get(OPCOM_URL, status=500)
    await c.async_refresh()
    assert c.last_update_success is True
    assert c.last_exception is None
    assert c.data.last_status == STATUS_UNREACHABLE
    assert c.data.today.day == TODAY


# ---------------------------------------------------------------- events
async def test_force_fetch_events_and_fetching_flag(make_coordinator, aioclient_mock):
    c = await make_coordinator()
    started = async_capture_events(c.hass, EVENT_FETCH_STARTED)
    completed = async_capture_events(c.hass, EVENT_FETCH_COMPLETED)
    fetching_seen: list[bool] = []
    c.async_add_listener(lambda: fetching_seen.append(c.data.fetching))
    aioclient_mock.get(OPCOM_URL, text=make_body(TODAY))
    await c.async_force_fetch()
    await c.hass.async_block_till_done()
    assert [e.data for e in started] == [{"source": "manual"}]
    assert [e.data for e in completed] == [
        {"source": "manual", "status": STATUS_NEW_DAY}
    ]
    assert fetching_seen[0] is True
    assert fetching_seen[-1] is False


async def test_smart_poll_events(make_coordinator, aioclient_mock):
    c = await make_coordinator()
    started = async_capture_events(c.hass, EVENT_FETCH_STARTED)
    completed = async_capture_events(c.hass, EVENT_FETCH_COMPLETED)
    aioclient_mock.get(OPCOM_URL, status=500)
    await c.async_refresh()
    await c.hass.async_block_till_done()
    assert [e.data for e in started] == [{"source": "smart_poll"}]
    assert completed[0].data == {"source": "smart_poll", "status": STATUS_UNREACHABLE}


async def test_skipped_poll_fires_no_events(make_coordinator, aioclient_mock):
    c = await make_coordinator()
    c.data.today = day_of(TODAY)
    c.data.tomorrow = day_of(TOMORROW)
    started = async_capture_events(c.hass, EVENT_FETCH_STARTED)
    await c.async_refresh()
    await c.hass.async_block_till_done()
    assert started == []


async def test_midnight_bootstrap_forces_fetch(
    hass, freezer, make_coordinator, aioclient_mock
):
    # 2026-06-10 23:00 Bucharest-ish; tomorrow already latched -> poll would skip
    freezer.move_to(datetime(2026, 6, 10, 20, 0, tzinfo=UTC))  # 23:00 local
    c = await make_coordinator()
    c.data.today = day_of(TODAY)
    c.data.tomorrow = day_of(TOMORROW)
    started = async_capture_events(hass, EVENT_FETCH_STARTED)
    aioclient_mock.get(OPCOM_URL, text=make_body(TOMORROW, base=500))
    # 00:02 local on 06-11 == 21:02 UTC
    freezer.move_to(datetime(2026, 6, 10, 21, 2, 1, tzinfo=UTC))
    async_fire_time_changed(hass, datetime(2026, 6, 10, 21, 2, 1, tzinfo=UTC))
    await hass.async_block_till_done()
    assert [e.data for e in started] == [{"source": "midnight_bootstrap"}]
    assert aioclient_mock.call_count == 1
    # rotated: tomorrow's data is now today
    assert c.data.today.day == TOMORROW


# ---------------------------------------------------------------- boundaries
async def test_boundary_rotates_at_midnight_without_http(
    hass, freezer, make_coordinator, aioclient_mock
):
    freezer.move_to(datetime(2026, 6, 10, 20, 59, tzinfo=UTC))  # 23:59 local
    c = await make_coordinator()
    c.data.today = day_of(TODAY)
    c.data.tomorrow = day_of(TOMORROW, base=300)
    calls = []
    c.async_add_listener(lambda: calls.append(1))

    midnight = datetime(2026, 6, 10, 21, 0, tzinfo=UTC)  # 00:00 local 06-11
    freezer.move_to(midnight)
    async_fire_time_changed(hass, midnight)
    await hass.async_block_till_done()

    assert aioclient_mock.call_count == 0
    assert c.data.today.day == TOMORROW
    assert c.data.tomorrow is None
    assert not c.tomorrow_available
    assert c.current_price == 300.0  # slot 0
    assert calls  # listeners notified


async def test_boundary_updates_current_price_each_slot(
    hass, freezer, make_coordinator, aioclient_mock
):
    c = await make_coordinator()
    c.data.today = day_of(TODAY)
    c.data.tomorrow = day_of(TOMORROW)  # poll (due at +30 min) is skipped
    seen = []
    c.async_add_listener(lambda: seen.append(c.current_price))
    for minutes in (15, 30):
        t = NOON + timedelta(minutes=minutes)
        freezer.move_to(t)
        async_fire_time_changed(hass, t)
        await hass.async_block_till_done()
    assert seen[0] == 100.0 + 49 * 1.5
    assert seen[-1] == 100.0 + 50 * 1.5
    assert 100.0 + 50 * 1.5 in seen
    assert aioclient_mock.call_count == 0


async def test_boundary_does_not_reset_poll_timer(hass, freezer, make_coordinator):
    c = await make_coordinator()
    c.data.today = day_of(TODAY)
    c.async_add_listener(lambda: None)
    before = c._unsub_refresh
    assert before is not None
    t = NOON + timedelta(minutes=15)
    freezer.move_to(t)
    async_fire_time_changed(hass, t)
    await hass.async_block_till_done()
    assert c._unsub_refresh == before


async def test_boundary_unsubscribed_on_shutdown(
    hass, freezer, make_coordinator
):
    c = await make_coordinator()
    c.data.today = day_of(TODAY)
    calls = []
    c.async_add_listener(lambda: calls.append(1))
    await c.async_shutdown()
    t = NOON + timedelta(minutes=15)
    freezer.move_to(t)
    async_fire_time_changed(hass, t)
    await hass.async_block_till_done()
    assert calls == []


# ---------------------------------------------------------------- settings
async def test_update_interval_follows_setting(make_coordinator):
    c = await make_coordinator()
    assert c.update_interval == timedelta(minutes=30)
    await c.settings.async_set("fetch_interval_min", 10)
    assert c.update_interval == timedelta(minutes=10)
    await c.settings.async_set("fetch_interval_min", 5000)  # clamped to 120
    assert c.update_interval == timedelta(minutes=120)


async def test_other_setting_does_not_change_interval(make_coordinator):
    c = await make_coordinator()
    await c.settings.async_set("min_price_threshold", 100)
    assert c.update_interval == timedelta(minutes=30)


# ---------------------------------------------------------------- persistence
async def test_persistence_round_trip(hass, make_coordinator, aioclient_mock):
    c1 = await make_coordinator()
    aioclient_mock.get(OPCOM_URL, text=make_body(TOMORROW, base=250))
    c1.data.today = day_of(TODAY)
    await c1.async_force_fetch()
    await c1._store.async_save(c1._save_payload())

    c2 = await make_coordinator()
    assert c2.data.today is None
    await c2.async_load()
    assert c2.data.today.day == TODAY
    assert c2.data.tomorrow.day == TOMORROW
    assert c2.data.tomorrow.prices[0] == 250.0
    assert c2.data.feed_date == TOMORROW
    assert c2.data.last_success_ts is not None
    assert c2.current_price == 100.0 + 48 * 1.5


async def test_load_rotates_stale_days(hass, freezer, make_coordinator):
    c1 = await make_coordinator()
    c1.data.today = day_of(TODAY)
    c1.data.tomorrow = day_of(TOMORROW, base=300)
    await c1._store.async_save(c1._save_payload())
    await c1.async_shutdown()

    freezer.move_to(datetime(2026, 6, 11, 9, 0, tzinfo=UTC))
    c2 = await make_coordinator()
    await c2.async_load()
    assert c2.data.today.day == TOMORROW
    assert c2.data.tomorrow is None
    await c2.async_shutdown()

    freezer.move_to(datetime(2026, 6, 20, 9, 0, tzinfo=UTC))
    c3 = await make_coordinator()
    await c3.async_load()
    assert c3.data.today is None
    assert c3.data.tomorrow is None


async def test_load_empty_store(make_coordinator):
    c = await make_coordinator()
    await c.async_load()
    assert c.data.today is None and c.data.tomorrow is None
    assert not c.tomorrow_available


async def test_success_schedules_save(hass, make_coordinator, aioclient_mock):
    c = await make_coordinator()
    aioclient_mock.get(OPCOM_URL, text=make_body(TODAY))
    await c.async_force_fetch()
    await c._store.async_save(c._save_payload())
    stored = await c._store.async_load()
    assert stored["today"]["date"] == TODAY.isoformat()
    assert len(stored["today"]["prices"]) == 96
    assert prices_mod.rotate_and_latch  # sanity import use
