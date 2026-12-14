"""Tests for custom_components.opcom.prices (pure python)."""

from __future__ import annotations

import copy
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest

from custom_components.opcom.models import PriceDay
from custom_components.opcom.prices import (
    FeedParseError,
    classify_feed,
    current_slot_index,
    day_stats,
    expected_slot_count,
    parse_feed,
    price_at,
    rotate_and_latch,
    slot_starts,
    to_apex_series,
)

BUCHAREST = ZoneInfo("Europe/Bucharest")
UTC = timezone.utc

NORMAL = date(2026, 6, 10)
SPRING = date(2026, 3, 29)
FALL = date(2026, 10, 25)


def make_body(day: str = "2026-12-14", prices: list[float] | None = None, n: int = 96) -> str:
    if prices is None:
        prices = [round(100 + i * 1.5, 1) for i in range(n)]
    items = []
    for i, p in enumerate(prices, start=1):
        items.append(
            f"<strong>Interval {i}</strong><br>Preț [lei/MWh]: {p}<br>"
            f"Volum tranzacționat [MWh]: {1354.6 + i}<br>"
        )
    desc = f"<strong>Data: {day}</strong><br>" + "".join(items)
    return (
        '<?xml version="1.0" encoding="utf-8"?>'
        '<rss version="2.0"><channel><title>Prețuri PZU</title><item>'
        f"<title>PZU 15 min</title><description><![CDATA[{desc}]]></description>"
        "</item></channel></rss>"
    )


def mkday(day: date, n: int | None = None, base: float = 100.0) -> PriceDay:
    n = expected_slot_count(day) if n is None else n
    return PriceDay(day, [base + i for i in range(n)])


# ---------------------------------------------------------------- parse_feed
def test_parse_feed_ok():
    d, prices = parse_feed(make_body())
    assert d == date(2026, 12, 14)
    assert len(prices) == 96
    assert prices[0] == 100.0
    assert prices[1] == 101.5
    assert all(isinstance(p, float) for p in prices)


def test_parse_feed_negative_and_integer_prices():
    vals = [50.0 + i for i in range(96)]
    vals[3] = -12.5
    vals[10] = -0.01
    vals[20] = 0.0
    vals[30] = 1619.1
    d, prices = parse_feed(make_body(prices=vals))
    assert prices[3] == -12.5
    assert prices[10] == -0.01
    assert prices[20] == 0.0
    assert prices[30] == 1619.1
    # integer without decimals
    body = make_body(prices=vals).replace("Preț [lei/MWh]: 51.0", "Preț [lei/MWh]: -7", 1)
    assert parse_feed(body)[1][1] == -7.0


def test_parse_feed_dst_counts():
    assert len(parse_feed(make_body(n=92))[1]) == 92
    assert len(parse_feed(make_body(n=100))[1]) == 100


def test_parse_feed_does_not_read_volume():
    # volume line has "[MWh]" not "lei/MWh]" and must not be counted
    d, prices = parse_feed(make_body())
    assert len(prices) == 96
    assert 1355.6 not in prices


def test_parse_feed_no_date():
    body = make_body().replace("Data:", "Dată")
    with pytest.raises(FeedParseError):
        parse_feed(body)


def test_parse_feed_invalid_date():
    with pytest.raises(FeedParseError):
        parse_feed(make_body(day="2026-13-45"))


@pytest.mark.parametrize("n", [0, 95, 97, 91, 101])
def test_parse_feed_bad_count(n):
    with pytest.raises(FeedParseError):
        parse_feed(make_body(n=n))


def test_parse_feed_empty_body():
    with pytest.raises(FeedParseError):
        parse_feed("")


def test_feed_parse_error_is_value_error():
    assert issubclass(FeedParseError, ValueError)


# ------------------------------------------------------- DST / slot counting
def test_real_2026_dst_dates():
    # Sanity-check the dates used in these tests against zoneinfo itself.
    assert datetime(2026, 3, 29, 12, tzinfo=BUCHAREST).utcoffset() == timedelta(hours=3)
    assert datetime(2026, 3, 28, 12, tzinfo=BUCHAREST).utcoffset() == timedelta(hours=2)
    assert datetime(2026, 10, 25, 12, tzinfo=BUCHAREST).utcoffset() == timedelta(hours=2)
    assert datetime(2026, 10, 24, 12, tzinfo=BUCHAREST).utcoffset() == timedelta(hours=3)


def test_expected_slot_count():
    assert expected_slot_count(NORMAL) == 96
    assert expected_slot_count(SPRING) == 92
    assert expected_slot_count(FALL) == 100
    assert expected_slot_count(date(2026, 12, 14)) == 96


def test_slot_starts_normal():
    s = slot_starts(NORMAL)
    assert len(s) == 96
    # summer: local midnight = 21:00 UTC previous day
    assert s[0] == datetime(2026, 6, 9, 21, 0, tzinfo=UTC)
    assert s[-1] == datetime(2026, 6, 10, 20, 45, tzinfo=UTC)
    assert all(x.tzinfo is not None and x.utcoffset() == timedelta(0) for x in s)
    assert all(b - a == timedelta(minutes=15) for a, b in zip(s, s[1:]))


def test_slot_starts_spring_forward():
    s = slot_starts(SPRING)
    assert len(s) == 92
    # 29 Mar 00:00 EET (+2) = 28 Mar 22:00 UTC; next midnight EEST (+3) = 29 Mar 21:00 UTC
    assert s[0] == datetime(2026, 3, 28, 22, 0, tzinfo=UTC)
    assert s[-1] == datetime(2026, 3, 29, 20, 45, tzinfo=UTC)
    assert all(b - a == timedelta(minutes=15) for a, b in zip(s, s[1:]))


def test_slot_starts_fall_back():
    s = slot_starts(FALL)
    assert len(s) == 100
    # 25 Oct 00:00 EEST (+3) = 24 Oct 21:00 UTC; next midnight EET (+2) = 25 Oct 22:00 UTC
    assert s[0] == datetime(2026, 10, 24, 21, 0, tzinfo=UTC)
    assert s[-1] == datetime(2026, 10, 25, 21, 45, tzinfo=UTC)
    assert all(b - a == timedelta(minutes=15) for a, b in zip(s, s[1:]))


def test_slot_starts_local_wall_clock_across_spring_gap():
    s = [x.astimezone(BUCHAREST) for x in slot_starts(SPRING)]
    # 03:00 local does not exist; index 11 is 02:45 EET, index 12 is 04:00 EEST
    assert (s[11].hour, s[11].minute) == (2, 45)
    assert (s[12].hour, s[12].minute) == (4, 0)


# --------------------------------------------------------- current_slot_index
def test_current_slot_index_normal():
    d = mkday(NORMAL)
    assert current_slot_index(d, datetime(2026, 6, 10, 0, 0, tzinfo=BUCHAREST)) == 0
    assert current_slot_index(d, datetime(2026, 6, 10, 0, 14, 59, tzinfo=BUCHAREST)) == 0
    assert current_slot_index(d, datetime(2026, 6, 10, 0, 15, tzinfo=BUCHAREST)) == 1
    assert current_slot_index(d, datetime(2026, 6, 10, 23, 59, tzinfo=BUCHAREST)) == 95


def test_current_slot_index_any_tz_and_outside():
    d = mkday(NORMAL)
    # same instant expressed in UTC
    assert current_slot_index(d, datetime(2026, 6, 9, 21, 0, tzinfo=UTC)) == 0
    assert current_slot_index(d, datetime(2026, 6, 9, 20, 59, tzinfo=UTC)) is None
    assert current_slot_index(d, datetime(2026, 6, 10, 21, 0, tzinfo=UTC)) is None
    assert current_slot_index(d, datetime(2026, 6, 11, 0, 0, tzinfo=BUCHAREST)) is None


def test_current_slot_index_spring_forward():
    d = mkday(SPRING)
    assert current_slot_index(d, datetime(2026, 3, 29, 2, 59, tzinfo=BUCHAREST)) == 11
    # 04:00 EEST wall clock follows the 02:45 slot directly
    assert current_slot_index(d, datetime(2026, 3, 29, 4, 0, tzinfo=BUCHAREST)) == 12
    assert current_slot_index(d, datetime(2026, 3, 29, 23, 59, tzinfo=BUCHAREST)) == 91
    assert current_slot_index(d, datetime(2026, 3, 30, 0, 0, tzinfo=BUCHAREST)) is None


def test_current_slot_index_fall_back():
    d = mkday(FALL)
    first = datetime(2026, 10, 25, 3, 0, tzinfo=BUCHAREST, fold=0)  # EEST
    second = datetime(2026, 10, 25, 3, 0, tzinfo=BUCHAREST, fold=1)  # EET
    assert current_slot_index(d, first) == 12
    assert current_slot_index(d, second) == 16  # one hour (4 slots) later
    assert current_slot_index(d, datetime(2026, 10, 25, 23, 59, tzinfo=BUCHAREST)) == 99
    assert current_slot_index(d, datetime(2026, 10, 26, 0, 0, tzinfo=BUCHAREST)) is None


# -------------------------------------------------------------------- price_at
def test_price_at_basic():
    d = mkday(NORMAL)
    assert price_at(d, datetime(2026, 6, 10, 0, 0, tzinfo=BUCHAREST)) == 100.0
    assert price_at(d, datetime(2026, 6, 10, 12, 20, tzinfo=BUCHAREST)) == 100.0 + 49
    assert price_at(d, datetime(2026, 6, 10, 23, 45, tzinfo=BUCHAREST)) == 195.0


def test_price_at_none_cases():
    d = mkday(NORMAL)
    assert price_at(None, datetime(2026, 6, 10, 1, tzinfo=BUCHAREST)) is None
    assert price_at(d, datetime(2026, 6, 11, 1, tzinfo=BUCHAREST)) is None
    assert price_at(PriceDay(NORMAL, []), datetime(2026, 6, 10, 1, tzinfo=BUCHAREST)) is None


def test_price_at_length_mismatch():
    # 96 prices on a 92-slot day (or vice versa) must not be indexed blindly
    now = datetime(2026, 3, 29, 12, tzinfo=BUCHAREST)
    assert price_at(mkday(SPRING, n=96), now) is None
    assert price_at(mkday(FALL, n=96), datetime(2026, 10, 25, 12, tzinfo=BUCHAREST)) is None
    assert price_at(mkday(SPRING), now) is not None


def test_price_at_negative_price():
    d = PriceDay(NORMAL, [-5.5] + [1.0] * 95)
    assert price_at(d, datetime(2026, 6, 10, 0, 5, tzinfo=BUCHAREST)) == -5.5


# ------------------------------------------------------------------- day_stats
def test_day_stats():
    d = PriceDay(NORMAL, [10.0, 20.0, 30.555, -4.0])
    st = day_stats(d)
    assert st == {"min": -4.0, "max": 30.56 if round(30.555, 2) == 30.56 else 30.55, "avg": round(56.555 / 4, 2)}


def test_day_stats_missing():
    none = {"min": None, "max": None, "avg": None}
    assert day_stats(None) == none
    assert day_stats(PriceDay(NORMAL, [])) == none


def test_day_stats_simple():
    st = day_stats(PriceDay(NORMAL, [1.0, 2.0, 3.0]))
    assert st == {"min": 1.0, "max": 3.0, "avg": 2.0}


# ---------------------------------------------------------------- classify_feed
def test_classify_feed():
    today = date(2026, 12, 14)
    assert classify_feed(today, today) == "today"
    assert classify_feed(date(2026, 12, 15), today) == "tomorrow"
    assert classify_feed(date(2026, 12, 13), today) == "other"
    assert classify_feed(date(2026, 12, 16), today) == "other"
    # month / year boundary
    assert classify_feed(date(2027, 1, 1), date(2026, 12, 31)) == "tomorrow"


# --------------------------------------------------------------- rotate_and_latch
T = date(2026, 6, 10)
Y = date(2026, 6, 9)
TM = date(2026, 6, 11)
TM2 = date(2026, 6, 12)


def test_rotate_noop_when_current():
    t, tm = mkday(T), mkday(TM)
    rt, rtm = rotate_and_latch(t, tm, None, T)
    assert rt is t and rtm is tm


def test_rotate_midnight():
    y, t = mkday(Y), mkday(T)
    # stored: today=yesterday, tomorrow=today(now)
    rt, rtm = rotate_and_latch(y, t, None, T)
    assert rt is t
    assert rtm is None


def test_rotate_midnight_keeps_nothing_else():
    rt, rtm = rotate_and_latch(mkday(Y), None, None, T)
    assert rt is None and rtm is None


def test_stale_days_discarded():
    rt, rtm = rotate_and_latch(mkday(date(2026, 6, 1)), mkday(date(2026, 6, 2)), None, T)
    assert rt is None and rtm is None


def test_tomorrow_wrong_date_discarded():
    rt, rtm = rotate_and_latch(mkday(T), mkday(TM2), None, T)
    assert rt is not None and rt.day == T
    assert rtm is None


def test_feed_today_sets_today():
    f = mkday(T, base=500)
    rt, rtm = rotate_and_latch(None, None, f, T)
    assert rt is f and rtm is None


def test_feed_tomorrow_sets_tomorrow():
    t = mkday(T)
    f = mkday(TM, base=500)
    rt, rtm = rotate_and_latch(t, None, f, T)
    assert rt is t and rtm is f


def test_feed_other_ignored():
    t, tm = mkday(T), mkday(TM)
    for other in (Y, TM2):
        rt, rtm = rotate_and_latch(t, tm, mkday(other), T)
        assert rt is t and rtm is tm


def test_feed_replaces_existing():
    t = mkday(T)
    f = mkday(T, base=900)
    rt, _ = rotate_and_latch(t, None, f, T)
    assert rt is f


def test_rotate_then_feed_tomorrow():
    # midnight rotation and a fresh tomorrow feed in the same call
    t = mkday(T)
    f = mkday(TM, base=700)
    rt, rtm = rotate_and_latch(mkday(Y), t, f, T)
    assert rt is t and rtm is f


def test_rotate_and_latch_no_mutation():
    y, t, f = mkday(Y), mkday(T), mkday(TM)
    snap = copy.deepcopy((y, t, f))
    rotate_and_latch(y, t, f, T)
    rotate_and_latch(t, None, f, T)
    assert (y, t, f) == snap


def test_rotate_none_inputs():
    assert rotate_and_latch(None, None, None, T) == (None, None)


# --------------------------------------------------------------- to_apex_series
def test_to_apex_series_normal():
    d = mkday(NORMAL)
    s = to_apex_series(d)
    assert len(s) == 96
    assert s[0] == [int(datetime(2026, 6, 9, 21, 0, tzinfo=UTC).timestamp() * 1000), 100.0]
    assert s[1][0] - s[0][0] == 15 * 60 * 1000
    assert isinstance(s[0][0], int)


def test_to_apex_series_dst_days():
    assert len(to_apex_series(mkday(SPRING))) == 92
    assert len(to_apex_series(mkday(FALL))) == 100


def test_to_apex_series_invalid():
    assert to_apex_series(None) == []
    assert to_apex_series(PriceDay(NORMAL, [])) == []
    assert to_apex_series(mkday(SPRING, n=96)) == []
