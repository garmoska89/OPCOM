"""Price coordinator: fetches, latches and rotates the OPCOM PZU prices.

Behavioural reference: legacy ``opcom_raw.yaml`` (smart poll, skip once tomorrow
is latched, 00:02 bootstrap, Fetch Now bypass) and ``opcom_prices.yaml``
(latching / rotation / 15-minute updates).

Design notes
------------
* Transient failures never raise ``UpdateFailed``: the previous data is kept so
  entities stay available, only ``PriceData.last_status`` changes.
* ``async_set_updated_data`` re-arms the polling timer. The slot-boundary push
  happens every 15 minutes, which would starve a 30-minute poll interval, so
  boundary/progress pushes use ``_push`` (set ``data`` + notify listeners)
  that leaves the poll timer alone.
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import replace
from datetime import date, datetime, time, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import aiohttp
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.event import (
    async_track_point_in_time,
    async_track_time_change,
)
from homeassistant.helpers.storage import Store
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator
from homeassistant.util import dt as dt_util

from . import prices
from .const import (
    DOMAIN,
    EVENT_FETCH_COMPLETED,
    EVENT_FETCH_STARTED,
    FETCH_RETRIES,
    FETCH_RETRY_DELAY_S,
    FETCH_TIMEOUT_S,
    MARKET_TZ,
    OPCOM_URL,
    STATUS_NETWORK_DOWN,
    STATUS_NEW_DAY,
    STATUS_PARSE_ERROR,
    STATUS_SAME_DATA,
    STATUS_SKIPPED,
    STATUS_UNREACHABLE,
    STORAGE_KEY_PRICES,
    STORAGE_VERSION,
    USER_AGENT,
)
from .models import PriceData, PriceDay
from .settings import OpcomSettings

_LOGGER = logging.getLogger(__name__)
_TZ = ZoneInfo(MARKET_TZ)

SOURCE_SMART_POLL = "smart_poll"
SOURCE_MIDNIGHT = "midnight_bootstrap"
SOURCE_MANUAL = "manual"

SAVE_DELAY_S = 1.0
BOOTSTRAP_TIME = time(0, 2)


class _FetchFailure(Exception):
    """Internal: a fetch attempt failed with the given status."""

    def __init__(self, status: str, message: str) -> None:
        super().__init__(message)
        self.status = status


class OpcomPriceCoordinator(DataUpdateCoordinator[PriceData]):
    """Fetches OPCOM prices and exposes today/tomorrow with slot-exact updates."""

    def __init__(
        self,
        hass: HomeAssistant,
        entry: ConfigEntry,
        settings: OpcomSettings,
        session: aiohttp.ClientSession | None = None,
    ) -> None:
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=f"{DOMAIN}_prices",
            update_interval=timedelta(minutes=settings.get("fetch_interval_min")),
        )
        self.entry = entry
        self.settings = settings
        self._session = session
        self._store: Store = Store(
            hass, STORAGE_VERSION, f"{STORAGE_KEY_PRICES}.{entry.entry_id}"
        )
        self.data = PriceData()
        # Delay between fetch attempts; tests set this to 0.
        self.retry_delay: float = FETCH_RETRY_DELAY_S
        self._fetch_lock = asyncio.Lock()
        self._source = SOURCE_SMART_POLL
        self._unsub: list[CALLBACK_TYPE] = []
        self._unsub_bootstrap: CALLBACK_TYPE | None = None
        self._started = False
        self._shutdown = False

        self._unsub.append(settings.async_add_listener(self._on_setting_changed))
        self._unsub.append(
            async_track_time_change(
                hass, self._async_on_boundary, minute=(0, 15, 30, 45), second=0
            )
        )
        self._schedule_bootstrap()

    # ------------------------------------------------------------------ helpers
    @staticmethod
    def _local_today(now: datetime | None = None) -> date:
        return (now or dt_util.now()).astimezone(_TZ).date()

    @callback
    def _push(self, data: PriceData) -> None:
        """Set data and notify listeners WITHOUT re-arming the poll timer."""
        self.data = data
        self.last_update_success = True
        self.async_update_listeners()

    def _save_payload(self) -> dict[str, Any]:
        d = self.data
        return {
            "today": d.today.as_dict() if d.today else None,
            "tomorrow": d.tomorrow.as_dict() if d.tomorrow else None,
            "last_success_ts": d.last_success_ts,
            "feed_date": d.feed_date.isoformat() if d.feed_date else None,
        }

    def _schedule_save(self) -> None:
        self._store.async_delay_save(self._save_payload, SAVE_DELAY_S)

    # ------------------------------------------------------------------ load
    async def async_load(self) -> None:
        """Restore stored days (rotated to today) so entities have values at startup."""
        raw = await self._store.async_load() or {}
        today = _safe_day(raw.get("today"))
        tomorrow = _safe_day(raw.get("tomorrow"))
        feed_date = None
        if raw.get("feed_date"):
            try:
                feed_date = date.fromisoformat(raw["feed_date"])
            except ValueError:
                feed_date = None
        today, tomorrow = prices.rotate_and_latch(
            today, tomorrow, None, self._local_today()
        )
        ts = raw.get("last_success_ts")
        self.data = PriceData(
            today=today,
            tomorrow=tomorrow,
            last_success_ts=float(ts) if isinstance(ts, (int, float)) else None,
            feed_date=feed_date,
        )

    # ------------------------------------------------------------------ properties
    @property
    def current_price(self) -> float | None:
        """Current slot price in lei/MWh."""
        return prices.price_at(self.data.today, dt_util.now())

    @property
    def current_price_kwh(self) -> float | None:
        p = self.current_price
        return None if p is None else round(p / 1000, 4)

    @property
    def tomorrow_available(self) -> bool:
        t = self.data.tomorrow
        return t is not None and bool(t.prices)

    @property
    def stats_today(self) -> dict:
        return prices.day_stats(self.data.today)

    @property
    def stats_tomorrow(self) -> dict:
        return prices.day_stats(self.data.tomorrow)

    # ------------------------------------------------------------------ settings
    @callback
    def _on_setting_changed(self, key: str, old: Any, new: Any) -> None:
        if key != "fetch_interval_min":
            return
        self.update_interval = timedelta(minutes=float(new))
        if self._listeners and not self._shutdown:
            self._schedule_refresh()

    # ------------------------------------------------------------------ timers
    @callback
    def _async_on_boundary(self, _now: datetime) -> None:
        """Slot boundary: rotate against local today, push without HTTP."""
        if self._shutdown:
            return
        d = self.data
        today, tomorrow = prices.rotate_and_latch(
            d.today, d.tomorrow, None, self._local_today()
        )
        changed = today is not d.today or tomorrow is not d.tomorrow
        self._push(replace(d, today=today, tomorrow=tomorrow))
        if changed:
            self._schedule_save()

    def _next_bootstrap(self) -> datetime:
        now = dt_util.now().astimezone(_TZ)
        target = datetime.combine(now.date(), BOOTSTRAP_TIME, tzinfo=_TZ)
        if target <= now:
            target = datetime.combine(
                now.date() + timedelta(days=1), BOOTSTRAP_TIME, tzinfo=_TZ
            )
        return target

    def _schedule_bootstrap(self) -> None:
        if self._unsub_bootstrap:
            self._unsub_bootstrap()
        self._unsub_bootstrap = async_track_point_in_time(
            self.hass, self._async_on_bootstrap, self._next_bootstrap()
        )

    async def _async_on_bootstrap(self, _now: datetime) -> None:
        self._unsub_bootstrap = None
        if self._shutdown:
            return
        self._schedule_bootstrap()
        await self._async_fetch_with_events(SOURCE_MIDNIGHT, force=True)

    # ------------------------------------------------------------------ public fetch
    async def async_force_fetch(self) -> None:
        """Fetch Now: bypasses the 'tomorrow already latched' skip rule."""
        await self._async_fetch_with_events(SOURCE_MANUAL, force=True)

    async def _async_update_data(self) -> PriceData:
        """Scheduled (smart poll) refresh. Never raises on transient failures."""
        source, self._source = self._source, SOURCE_SMART_POLL
        try:
            await self._async_fetch_with_events(source, force=False, push=False)
        except Exception:  # noqa: BLE001 - keep last good data
            _LOGGER.exception("Unexpected error while fetching OPCOM prices")
        return self.data

    async def _async_fetch_with_events(
        self, source: str, *, force: bool, push: bool = True
    ) -> None:
        async with self._fetch_lock:
            # Rotate first so the skip rule looks at the right "tomorrow".
            d = self.data
            today, tomorrow = prices.rotate_and_latch(
                d.today, d.tomorrow, None, self._local_today()
            )
            self.data = d = replace(d, today=today, tomorrow=tomorrow)

            if not force and d.tomorrow is not None and d.tomorrow.prices:
                self.data = replace(d, last_status=STATUS_SKIPPED)
                _LOGGER.debug("OPCOM fetch skipped: tomorrow already latched")
                if push:
                    self._push(self.data)
                return

            self._push(replace(d, fetching=True))
            self.hass.bus.async_fire(EVENT_FETCH_STARTED, {"source": source})
            status = STATUS_NETWORK_DOWN
            try:
                status = await self._async_fetch_and_latch()
            finally:
                self.data = replace(self.data, fetching=False)
                self.hass.bus.async_fire(
                    EVENT_FETCH_COMPLETED, {"source": source, "status": status}
                )
            if push:
                self._push(self.data)

    # ------------------------------------------------------------------ HTTP
    async def _async_fetch_body(self) -> str:
        """GET the feed with retries. Raises _FetchFailure."""
        session = self._session or async_get_clientsession(self.hass)
        headers = {"User-Agent": USER_AGENT}
        timeout = aiohttp.ClientTimeout(total=FETCH_TIMEOUT_S)
        failure: _FetchFailure | None = None
        for attempt in range(1, FETCH_RETRIES + 1):
            try:
                async with session.get(
                    OPCOM_URL, headers=headers, timeout=timeout
                ) as resp:
                    if resp.status != 200:
                        failure = _FetchFailure(
                            STATUS_UNREACHABLE, f"HTTP {resp.status}"
                        )
                    else:
                        return await resp.text(errors="replace")
            except (aiohttp.ClientError, asyncio.TimeoutError, OSError) as err:
                failure = _FetchFailure(
                    STATUS_NETWORK_DOWN, f"{type(err).__name__}: {err}"
                )
            _LOGGER.debug(
                "OPCOM fetch attempt %d/%d failed: %s", attempt, FETCH_RETRIES, failure
            )
            if attempt < FETCH_RETRIES:
                await asyncio.sleep(self.retry_delay)
        assert failure is not None
        raise failure

    async def _async_fetch_and_latch(self) -> str:
        """Perform the HTTP fetch; update self.data; return the status."""
        now_ts = dt_util.utcnow().timestamp()
        d = self.data
        try:
            body = await self._async_fetch_body()
            feed_date, feed_prices = prices.parse_feed(body)
            expected = prices.expected_slot_count(feed_date)
            if len(feed_prices) != expected:
                raise prices.FeedParseError(
                    f"{len(feed_prices)} prices for {feed_date}, expected {expected}"
                )
        except _FetchFailure as err:
            _LOGGER.warning("OPCOM fetch failed (%s): %s", err.status, err)
            self.data = replace(d, last_status=err.status, last_fetch_ts=now_ts)
            return err.status
        except prices.FeedParseError as err:
            _LOGGER.warning("OPCOM feed could not be parsed: %s", err)
            self.data = replace(
                d, last_status=STATUS_PARSE_ERROR, last_fetch_ts=now_ts
            )
            return STATUS_PARSE_ERROR

        known = {x.day for x in (d.today, d.tomorrow) if x is not None}
        status = STATUS_SAME_DATA if feed_date in known else STATUS_NEW_DAY
        today, tomorrow = prices.rotate_and_latch(
            d.today,
            d.tomorrow,
            PriceDay(feed_date, feed_prices),
            self._local_today(),
        )
        if feed_date not in {x.day for x in (today, tomorrow) if x is not None}:
            _LOGGER.warning(
                "OPCOM feed date %s is neither today nor tomorrow; not latched",
                feed_date,
            )
        self.data = replace(
            d,
            today=today,
            tomorrow=tomorrow,
            last_status=status,
            last_fetch_ts=now_ts,
            last_success_ts=now_ts,
            feed_date=feed_date,
        )
        self._schedule_save()
        return status

    # ------------------------------------------------------------------ shutdown
    async def async_shutdown(self) -> None:
        self._shutdown = True
        for unsub in self._unsub:
            unsub()
        self._unsub.clear()
        if self._unsub_bootstrap:
            self._unsub_bootstrap()
            self._unsub_bootstrap = None
        await super().async_shutdown()
        if self.data.today or self.data.tomorrow:
            await self._store.async_save(self._save_payload())


def _safe_day(raw: dict | None) -> PriceDay | None:
    try:
        return PriceDay.from_dict(raw)
    except (KeyError, TypeError, ValueError):
        return None
