"""Completed, timestamp-aligned minute prices for watch-window surge alerts."""
from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime, timedelta
import math
from statistics import median
from typing import Iterable, Mapping

import requests

from minute_history import SINA_URL, local_asof
from trading_core.securities import is_tradable_security, normalize_code


MIN_GAIN_PCT = 2.0
MIN_TURNOVER_MULTIPLE = 3.0
SURGE_COOLDOWN = timedelta(minutes=30)
_CN_ENDS = tuple(range(9 * 60 + 31, 11 * 60 + 31)) + tuple(range(13 * 60 + 1, 14 * 60 + 57))
_HK_ENDS = tuple(range(9 * 60 + 31, 12 * 60 + 1)) + tuple(range(13 * 60 + 1, 16 * 60 + 1))
_HK_TENCENT_URL = "https://web.ifzq.gtimg.cn/appstock/app/minute/query"
_HEADERS = {"User-Agent": "Mozilla/5.0"}
_TIMEOUT = (1.5, 2.5)


@dataclass(frozen=True)
class SurgeMinute:
    timestamp: datetime
    price: float
    turnover: float | None


@dataclass(frozen=True)
class SurgeAlert:
    code: str
    timestamp: datetime
    gain_pct: float
    turnover_multiple: float
    price: float
    benchmark_name: str = ""
    benchmark_gain_pct: float | None = None

    def to_dict(self) -> dict:
        return {
            "code": self.code,
            "timestamp": self.timestamp.isoformat(),
            "gain_pct": self.gain_pct,
            "turnover_multiple": self.turnover_multiple,
            "price": self.price,
            "benchmark_name": self.benchmark_name,
            "benchmark_gain_pct": self.benchmark_gain_pct,
        }

    @classmethod
    def from_dict(cls, item: Mapping) -> SurgeAlert:
        if not isinstance(item, Mapping):
            raise ValueError("Invalid surge alert")
        try:
            code = normalize_code(item["code"])
            timestamp = local_asof(datetime.fromisoformat(item["timestamp"]))
            gain = _number(item["gain_pct"])
            multiple = _number(item["turnover_multiple"])
            price = _number(item["price"])
            benchmark_name = str(item.get("benchmark_name") or "")
            benchmark_gain = item.get("benchmark_gain_pct")
            if benchmark_gain is not None:
                benchmark_gain = _number(benchmark_gain)
        except (AttributeError, KeyError, TypeError, ValueError) as exc:
            raise ValueError("Invalid surge alert") from exc
        if (not code or not is_tradable_security(code) or not required_window(code, timestamp)
                or price <= 0 or gain + 1e-9 < MIN_GAIN_PCT or multiple + 1e-9 < MIN_TURNOVER_MULTIPLE):
            raise ValueError("Invalid surge alert")
        return cls(code, timestamp, gain, multiple, price, benchmark_name, benchmark_gain)


def _number(value) -> float:
    if isinstance(value, bool):
        raise ValueError("Boolean is not a market value")
    number = float(value)
    if not math.isfinite(number):
        raise ValueError("Non-finite market value")
    return number


def _clock(code: str) -> tuple[int, ...]:
    return _HK_ENDS if code.startswith("hk") else _CN_ENDS


def _to_stamp(day: datetime, minute: int) -> datetime:
    return day.replace(hour=minute // 60, minute=minute % 60, second=0, microsecond=0)


def required_window(code: str, end: datetime) -> tuple[datetime, ...]:
    """Six exact consecutive trading-minute ends on the same day."""
    stamp = local_asof(end)
    if stamp.weekday() >= 5 or stamp.second or stamp.microsecond:
        return ()
    clock = _clock(code)
    try:
        position = clock.index(stamp.hour * 60 + stamp.minute)
    except ValueError:
        return ()
    if position < 5:
        return ()
    return tuple(_to_stamp(stamp, t) for t in clock[position - 5:position + 1])


def target_minute(code: str, now: datetime) -> datetime | None:
    """Return only the latest just-completed eligible minute, never catch up alerts."""
    observed = local_asof(now)
    end = observed.replace(second=0, microsecond=0)
    return end if observed.second >= 3 and required_window(code, end) else None


def _bar_lookup(bars: Iterable[SurgeMinute]) -> dict[datetime, SurgeMinute]:
    by_time = {}
    duplicate_times = set()
    for bar in bars:
        if bar.timestamp in by_time:
            duplicate_times.add(bar.timestamp)
        by_time[bar.timestamp] = bar
    return {stamp: value for stamp, value in by_time.items() if stamp not in duplicate_times}


def evaluate_surge(code: str, end: datetime, bars: Iterable[SurgeMinute]) -> tuple[bool, SurgeAlert | None]:
    """Return (complete input window, optional alert), independently of benchmarks."""
    window = required_window(code, end)
    if not window:
        return False, None
    observed = _bar_lookup(bars)
    samples = [observed.get(stamp) for stamp in window]
    if any(bar is None or bar.turnover is None or bar.price <= 0 or bar.turnover < 0
           or not math.isfinite(bar.price) or not math.isfinite(bar.turnover) for bar in samples):
        return False, None
    current = samples[-1]
    normal_amount = median(bar.turnover for bar in samples[:-1])
    if normal_amount <= 0:
        return True, None
    increase = (current.price / samples[-2].price - 1) * 100
    multiple = current.turnover / normal_amount
    if (not math.isfinite(increase) or not math.isfinite(multiple)
            or increase + 1e-9 < MIN_GAIN_PCT or multiple + 1e-9 < MIN_TURNOVER_MULTIPLE):
        return True, None
    return True, SurgeAlert(code, window[-1], increase, multiple, current.price)


def benchmark_for(code: str) -> tuple[str, str]:
    """Named same-minute reference, which is never an input to the alert."""
    known = {
        "sh600036": ("sz399986", "中证银行"),
        "sh600519": ("sz399997", "中证白酒"),
        "sh601899": ("sz399395", "国证有色"),
        "sh603986": ("sh000688", "科创50"),
        "hk01810": ("hkHSTECH", "恒生科技"),
    }
    if code in known:
        return known[code]
    if code.startswith("sh688"):
        return "sh000688", "科创50"
    if code.startswith(("sz300", "sz301")):
        return "sz399006", "创业板指"
    if code.startswith("hk"):
        return "hkHSI", "恒生指数"
    if code.startswith("sz"):
        return "sz399001", "深证成指"
    return "sh000001", "上证指数"


def with_benchmark(alert: SurgeAlert, name: str, bars: Iterable[SurgeMinute]) -> SurgeAlert:
    window = required_window(alert.code, alert.timestamp)
    if not window:
        return replace(alert, benchmark_name=name, benchmark_gain_pct=None)
    observed = _bar_lookup(bars)
    before, current = (observed.get(stamp) for stamp in window[-2:])
    change = None
    if (before is not None and current is not None and before.price > 0 and current.price > 0
            and math.isfinite(before.price) and math.isfinite(current.price)):
        change = (current.price / before.price - 1) * 100
    return replace(alert, benchmark_name=name, benchmark_gain_pct=change)


def parse_sina_minutes(payload) -> list[SurgeMinute]:
    if not isinstance(payload, list):
        return []
    bars = []
    for row in payload:
        try:
            stamp = local_asof(datetime.fromisoformat(row["day"]))
            price = _number(row["close"])
        except (KeyError, TypeError, ValueError):
            continue
        try:
            turnover = _number(row.get("amount"))
        except (TypeError, ValueError):
            turnover = None
        if not stamp.second and not stamp.microsecond and price > 0:
            bars.append(SurgeMinute(stamp, price, turnover))
    return bars


def parse_tencent_minutes(payload, code: str) -> list[SurgeMinute]:
    """Tencent end labels carry cumulative cash turnover, in native currency."""
    try:
        data = payload["data"][code]["data"]
        day = local_asof(datetime.strptime(str(data["date"]), "%Y%m%d"))
        rows = data["data"]
    except (KeyError, TypeError, ValueError):
        return []
    if not isinstance(rows, list):
        return []
    observed = {}
    duplicates = set()
    for row in rows:
        try:
            label, close, _volume, amount = str(row).split()[:4]
            clock = datetime.strptime(label, "%H%M").time()
            minute = clock.hour * 60 + clock.minute
            price = _number(close)
            turnover = _number(amount)
        except (TypeError, ValueError):
            continue
        if minute in observed:
            duplicates.add(minute)
        observed[minute] = (price, turnover)
    for minute in duplicates:
        observed.pop(minute, None)
    bars = []
    clock = _clock(code)
    # The 09:30 opening print anchors the first difference, without
    # entering the five-minute median. At 13:01, 12:00 remains the prior bar.
    for previous, minute in zip((9 * 60 + 30, *clock), clock):
        if minute not in observed:
            continue
        price, total = observed[minute]
        if price <= 0:
            continue
        baseline = observed.get(previous)
        turnover = total - baseline[1] if baseline and total >= baseline[1] >= 0 else None
        bars.append(SurgeMinute(_to_stamp(day, minute), price, turnover))
    return bars


def fetch_surge_minutes(code: str) -> list[SurgeMinute]:
    """Fetch a short raw A-share window, or HK full-day cumulative points."""
    if code.startswith("hk"):
        response = requests.get(
            _HK_TENCENT_URL, params={"code": code},
            headers={**_HEADERS, "Referer": "https://stockapp.finance.qq.com/"}, timeout=_TIMEOUT,
        )
        response.raise_for_status()
        return parse_tencent_minutes(response.json(), code)
    response = requests.get(
        SINA_URL, params={"symbol": code, "scale": "1", "ma": "no", "datalen": "18"},
        headers={**_HEADERS, "Referer": "https://finance.sina.com.cn/"}, timeout=_TIMEOUT,
    )
    response.raise_for_status()
    return parse_sina_minutes(response.json())
