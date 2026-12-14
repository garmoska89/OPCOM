"""Plain data models shared by the OPCOM modules (no Home Assistant imports)."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date


@dataclass
class PriceDay:
    """PZU prices of one delivery day.

    ``prices`` are lei/MWh in feed order. Interval k (0-based) is the k-th
    15-minute slot of the local (Europe/Bucharest) day. Length is 96 on normal
    days, 92 on the spring-forward day and 100 on the fall-back day.
    """

    day: date
    prices: list[float]

    def as_dict(self) -> dict:
        return {"date": self.day.isoformat(), "prices": list(self.prices)}

    @classmethod
    def from_dict(cls, data: dict | None) -> "PriceDay | None":
        if not data or not data.get("prices"):
            return None
        return cls(date.fromisoformat(data["date"]), [float(p) for p in data["prices"]])


@dataclass
class PriceData:
    """Coordinator data of the price fetcher."""

    today: PriceDay | None = None
    tomorrow: PriceDay | None = None
    last_status: str = "INIT"  # one of const.STATUS_*
    last_fetch_ts: float | None = None  # unix seconds of last HTTP attempt
    last_success_ts: float | None = None  # unix seconds of last successful parse
    feed_date: date | None = None  # date found in the last good feed
    fetching: bool = False
    extra: dict = field(default_factory=dict)
