"""Shared provider/strategy/GUI data objects, without Qt dependencies."""
from dataclasses import dataclass


@dataclass
class Quote:
    code: str
    name: str
    price: float
    change: float
    change_pct: float
    time_label: str
    source: str
    currency: str
    asof_date: str = ""


@dataclass
class MoneyFlow:
    code: str
    name: str
    date: str
    main_net: float
    super_large_net: float
    large_net: float
    medium_net: float
    small_net: float
    main_pct: float
    close: float
    change_pct: float
    source: str


@dataclass
class DailyKLine:
    code: str
    date: str
    open: float
    close: float
    high: float
    low: float
    volume: float
    amount: float
    amplitude: float
    change_pct: float
    change: float
    turnover: float
    source: str


@dataclass
class IntradayPoint:
    code: str
    time: str
    price: float
    volume: float
    amount: float
    avg_price: float
    source: str
    # Eastmoney's raw one-minute trend OHLC is retained for protective
    # observations. The provider label is conservatively enclosed by ±1 minute
    # until its exact start/end semantics can be certified.
    low: float | None = None
    high: float | None = None
    timestamp_semantics: str = "minute_label"
    duration_minutes: int = 1
    price_basis: str = "raw"
