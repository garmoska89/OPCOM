"""Pure-python OPCOM PZU price helpers (no Home Assistant imports)."""

from __future__ import annotations

import re
from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

from .const import MARKET_TZ, SLOT_MINUTES
from .models import PriceDay

_DATE_RE = re.compile(r"Data:\s*(\d{4}-\d{2}-\d{2})")
_PRICE_RE = re.compile(r"lei/MWh\]:\s*(-?[0-9]+(?:\.[0-9]+)?)")
_VALID_COUNTS = (92, 96, 100)
_SLOT = timedelta(minutes=SLOT_MINUTES)
_TZ = ZoneInfo(MARKET_TZ)


class FeedParseError(ValueError):
    """The OPCOM feed body could not be parsed into a valid price day."""


def parse_feed(body: str) -> tuple[date, list[float]]:
    """Parse the OPCOM RSS body into (delivery date, prices lei/MWh)."""
    m = _DATE_RE.search(body or "")
    if not m:
        raise FeedParseError("no delivery date found in feed")
    try:
        feed_date = date.fromisoformat(m.group(1))
    except ValueError as err:
        raise FeedParseError(f"invalid delivery date {m.group(1)!r}") from err
    prices = [float(p) for p in _PRICE_RE.findall(body)]
    if len(prices) not in _VALID_COUNTS:
        raise FeedParseError(
            f"unexpected number of prices: {len(prices)} (expected 92/96/100)"
        )
    return feed_date, prices


def _day_span_utc(day: date) -> tuple[datetime, datetime]:
    """UTC instants of local midnight of ``day`` and of the next local day."""
    start = datetime.combine(day, time.min, tzinfo=_TZ).astimezone(timezone.utc)
    end = datetime.combine(day + timedelta(days=1), time.min, tzinfo=_TZ).astimezone(
        timezone.utc
    )
    return start, end


def expected_slot_count(day: date) -> int:
    """Number of 15-minute slots in the local Europe/Bucharest day."""
    start, end = _day_span_utc(day)
    return int((end - start) / _SLOT)


def slot_starts(day: date) -> list[datetime]:
    """Tz-aware UTC start of every 15-minute slot of the local day."""
    start, end = _day_span_utc(day)
    return [start + i * _SLOT for i in range(int((end - start) / _SLOT))]


def current_slot_index(day: PriceDay, now: datetime) -> int | None:
    """Index of the slot of ``day`` containing ``now`` (None if outside)."""
    start, end = _day_span_utc(day.day)
    now_utc = now.astimezone(timezone.utc)
    if now_utc < start or now_utc >= end:
        return None
    return int((now_utc - start) // _SLOT)


def price_at(day: PriceDay | None, now: datetime) -> float | None:
    """Price (lei/MWh) of the slot containing ``now``, or None."""
    if day is None or not day.prices:
        return None
    if len(day.prices) != expected_slot_count(day.day):
        return None
    k = current_slot_index(day, now)
    if k is None or k >= len(day.prices):
        return None
    return day.prices[k]


def day_stats(day: PriceDay | None) -> dict:
    """Min / max / average of a day's prices rounded to 2 decimals."""
    if day is None or not day.prices:
        return {"min": None, "max": None, "avg": None}
    p = day.prices
    return {
        "min": round(min(p), 2),
        "max": round(max(p), 2),
        "avg": round(sum(p) / len(p), 2),
    }


def classify_feed(feed_date: date, today: date) -> str:
    """Return "today", "tomorrow" or "other" for a feed's delivery date."""
    if feed_date == today:
        return "today"
    if feed_date == today + timedelta(days=1):
        return "tomorrow"
    return "other"


def rotate_and_latch(
    today_day: PriceDay | None,
    tomorrow_day: PriceDay | None,
    feed: PriceDay | None,
    local_today: date,
) -> tuple[PriceDay | None, PriceDay | None]:
    """Rotate stored days to ``local_today`` then latch the fresh feed.

    Pure: inputs are never mutated.
    """
    today, tomorrow = today_day, tomorrow_day

    if tomorrow is not None and tomorrow.day == local_today:
        today, tomorrow = tomorrow, None
    if today is not None and today.day != local_today:
        # Only stale (past) days are explicitly discarded; a future-dated
        # "today" is equally invalid, so drop anything not matching.
        today = None
    if tomorrow is not None and tomorrow.day != local_today + timedelta(days=1):
        tomorrow = None

    if feed is not None:
        kind = classify_feed(feed.day, local_today)
        if kind == "today":
            today = feed
        elif kind == "tomorrow":
            tomorrow = feed

    return today, tomorrow


def to_apex_series(day: PriceDay | None) -> list[list]:
    """[[epoch_ms_utc, price], ...] per slot for charts ([] if invalid)."""
    if day is None or not day.prices:
        return []
    starts = slot_starts(day.day)
    if len(starts) != len(day.prices):
        return []
    return [[int(s.timestamp() * 1000), p] for s, p in zip(starts, day.prices)]
