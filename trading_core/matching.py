"""Pure limit-price matching; account mutation and event publication are separate.

A daily bar cannot establish intraday queue priority or trade ordering. These
helpers select an eligible price under the declared simplified model only.
They do not claim fills at a locked price limit or fill volume availability.
"""
from __future__ import annotations

import math
import datetime as dt

from .securities import as_date, normalize_order_side


def _positive(value) -> float | None:
    if isinstance(value, bool):
        return None
    try:
        number = float(value)
        return number if math.isfinite(number) and number > 0 else None
    except (TypeError, ValueError, OverflowError):
        return None


def quote_limit_price(side: str, market_price: float, limit_price: float) -> float | None:
    action = normalize_order_side(side)
    price, limit = _positive(market_price), _positive(limit_price)
    if not action or price is None or limit is None:
        return None
    if (action == "BUY" and price <= limit) or (action == "SELL" and price >= limit):
        return price
    return None


def entry_invalidation_reason(known_price: float, protection_price: float) -> str | None:
    """Check a local strategy entry using only a price known before its fill.

    A protection price is a property of that signal, not a portfolio limit.
    The caller decides which strategy orders use this check. An absent price
    leaves non-structural orders to their ordinary validation.
    """
    price, protection = _positive(known_price), _positive(protection_price)
    if price is not None and protection is not None and price <= protection:
        return "buy_setup_invalidated"
    return None


def entry_history_invalidation_reason(completed_rows: list[dict], confirmed_at: str,
                                      protection_price: float) -> str | None:
    """A known post-confirmation break permanently invalidates that entry.

    The caller must provide only completed bars available at the current clock.
    This function never treats the confirmation bar's earlier low as a later
    failure, nor assumes that an absent bar was observed.
    """
    if not confirmed_at:
        return None
    for row in completed_rows:
        if str(row.get("date") or "") > confirmed_at:
            if entry_invalidation_reason(row.get("low"), protection_price):
                return "buy_setup_invalidated_history"
    return None


def bar_limit_price(side: str, limit_price: float, open_price: float, high: float, low: float,
                    close: float, volume: float, *, phase: str = "any") -> float | None:
    """Gap improvement at open; otherwise limit touch inside the observed range.

``open`` only considers the open. ``intraday`` only considers the limit itself
inside [low, high], preventing impossible fills outside the day's range when
an order lacked buying power at the open. Cash sequencing belongs to replay.
    """
    if phase not in ("any", "open", "intraday"):
        raise ValueError("Unknown matching phase")
    action = normalize_order_side(side)
    prices = [_positive(value) for value in (limit_price, open_price, high, low, close)]
    if not action or any(value is None for value in prices) or _positive(volume) is None:
        return None
    limit, opening, hi, lo, closing = prices
    if not lo <= min(opening, closing) <= max(opening, closing) <= hi:
        return None
    if phase != "intraday":
        matched = quote_limit_price(action, opening, limit)
        if matched is not None:
            return matched
    if phase != "open" and lo <= limit <= hi:
        return limit
    return None


def signal_confirmation_error(confirmed_date, execution_date, *, protective: bool = False, interval="1d") -> str | None:
    """Daily after-date or minute after-timestamp causality, separate from TTL."""
    if protective:
        return None
    if interval in ("5m", "30m", "60m"):
        from local_strategy_runtime import observation_timestamp
        confirmed = observation_timestamp(confirmed_date)
        execution = observation_timestamp(execution_date.isoformat() if hasattr(execution_date,"hour") else execution_date)
        if confirmed is None or execution is None:
            return "分钟信号缺少可核验的完整确认时间，等待修正"
        if execution.tzinfo is not None:
            execution = execution.astimezone(dt.timezone(dt.timedelta(hours=8))).replace(tzinfo=None)
        if execution <= confirmed:
            return "分钟信号须在已完成确认K线之后成交，不能使用确认前报价"
        return None
    if interval != "1d":
        return "本地策略周期无效，等待修正"
    try:
        confirmed, execution = as_date(confirmed_date), as_date(execution_date)
    except (ValueError, TypeError):
        return "本地信号缺少可核验的确认日期，等待修正"
    if confirmed >= execution:
        return "日线信号须在确认日之后成交；委托持续有效"
    return None
