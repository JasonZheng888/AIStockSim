"""Execution helpers shared by the local signal panel and order matching.

The signal model consumes completed daily/minute bars. Quotes and the order book are
separate inputs: a historical signal never grants permission to fill an order.
"""
from __future__ import annotations

import datetime as dt
import math


def next_session(day: str, code: str, calendar: dict) -> str:
    market = calendar.get("markets", {}).get("hk" if code.startswith("hk") else "cn", {})
    closed = set(market.get("closed_dates", []))
    date = dt.date.fromisoformat(day)
    for _ in range(60):
        date += dt.timedelta(days=1)
        if date.weekday() < 5 and date.isoformat() not in closed:
            return date.isoformat()
    raise ValueError("交易日历无法确定下一交易日")


def session_close(day: str, code: str, calendar: dict) -> dt.datetime:
    market = calendar.get("markets", {}).get("hk" if code.startswith("hk") else "cn", {})
    hour = 16 if code.startswith("hk") else 15
    if code.startswith("hk") and day in market.get("half_days", []):
        hour = 12
    return dt.datetime.combine(dt.date.fromisoformat(day), dt.time(hour))


def completed_bars(rows: list[dict], code: str, now: dt.datetime, calendar: dict) -> tuple[list[dict], list[str]]:
    """Keep a continuous valid suffix; never splice around an invalid OHLC bar."""
    result, warnings = [], []
    last_date = ""
    for row in rows:
        day = str(row.get("date", ""))[:10]
        if day > now.date().isoformat():
            continue
        try:
            close_time = session_close(day, code, calendar)
            if now < close_time + dt.timedelta(minutes=5):
                continue
            values = [float(row[k]) for k in ("open", "high", "low", "close")]
            op, hi, lo, cl = values
            valid = (all(math.isfinite(v) and v > 0 for v in values)
                     and lo <= min(op, cl) <= max(op, cl) <= hi
                     and day > last_date)
        except (ValueError, TypeError, KeyError):
            valid = False
        if not valid:
            result = []
            warnings = ["历史含无效或乱序价格，仅使用最后异常之后的连续日K"]
            last_date = day
            continue
        last_date = day
        result.append(row)
    return result, warnings


def quote_freshness_error(quote, now: dt.datetime) -> str | None:
    try:
        price = float(quote.price)
        if not math.isfinite(price) or price <= 0:
            return "报价价格无效，等待刷新"
    except (AttributeError, TypeError, ValueError, OverflowError):
        return "报价价格无效，等待刷新"
    day = str(getattr(quote, "asof_date", "") or "").replace("/", "-")
    try:
        stamp = dt.datetime.fromisoformat(day + " " + str(quote.time_label))
        age = (now - stamp).total_seconds()
    except (ValueError, AttributeError):
        return "报价缺少可核验的日期或时间，等待刷新"
    if age < -60 or age > 300:
        return "报价非当前5分钟内，等待新行情"
    return None


def order_quantity(settings: dict, code: str, minimum: int) -> int:
    """Explicit shares per order; the initial lot is a visible, editable default."""
    quantities = settings.get("local_order_quantities", {})
    value = quantities.get(code, minimum) if isinstance(quantities, dict) else minimum
    try:
        quantity = int(value)
        if isinstance(value, bool) or float(value) != quantity:
            return 0
        return quantity
    except (TypeError, ValueError, OverflowError):
        return 0


def observation_timestamp(value):
    """Require a full dated timestamp; time-only labels never establish proof."""
    if not isinstance(value, str) or len(value) < 16:
        return None
    try:
        stamp = dt.datetime.fromisoformat(value.replace("/", "-"))
        if stamp.tzinfo is not None:
            stamp = stamp.astimezone(dt.timezone(dt.timedelta(hours=8))).replace(tzinfo=None)
        return stamp
    except (TypeError, ValueError):
        return None


def pending_lot_distributions(lot, code, day, applied_dates=()):
    """Known ex-right holdings need an actual entitlement/account adjustment.

    Research signal-price adjustment does not modify live holdings. Until a
    separately verified account adjustment is recorded, do not compare new
    raw prices against old protection levels or fabricate bonus shares.
    """
    from corporate_action_catalog import KNOWN_ACTIONS
    applied = set(lot.get("corporate_actions_applied") or []) | set(applied_dates or [])
    bought = str(lot.get("buy_date") or "")[:10]
    return [a for a in KNOWN_ACTIONS.get(code, []) if bought and bought <= a["record_date"]
            and a["ex_date"] <= str(day)[:10] and a["ex_date"] not in applied]


def intraday_stop_observation(lot, code, points, now, applied_dates=()):
    """Return evidence of a completed, raw, after-entry observation only.

    Historical lows arm an exit; they never supply a historical fill price.
    Old lots with only a buy date conservatively exclude the whole entry day.
    Missing/ambiguous interval labels, stale days, other codes and future bars
    cannot arm anything. Ambiguous minute labels use an enclosing ±1m window.
    """
    if pending_lot_distributions(lot, code, now.date().isoformat(), applied_dates):
        return None
    try:
        stop = float(lot.get("structure_stop") or 0)
        if not math.isfinite(stop) or stop <= 0:
            return None
    except (TypeError, ValueError):
        return None
    entry = observation_timestamp(lot.get("buy_at") or lot.get("buy_time"))
    buy_day = str(lot.get("buy_date") or "")[:10]
    if not buy_day:
        return None
    for point in points or []:
        get = point.get if isinstance(point, dict) else lambda k, default=None: getattr(point, k, default)
        if get("code") != code or get("price_basis", "raw") != "raw":
            continue
        stamp = observation_timestamp(get("time") or get("date"))
        if stamp is None or stamp.date() != now.date() or stamp.weekday() >= 5:
            continue
        minute = stamp.hour*60 + stamp.minute
        sessions = ((570,720),(780,960)) if code.startswith("hk") else ((570,690),(780,900))
        if not any(start < minute <= end for start,end in sessions):
            continue
        semantics = get("timestamp_semantics", "minute_label")
        minutes = get("duration_minutes", 1)
        if isinstance(minutes, bool) or minutes not in (1, 5):
            continue
        if semantics == "bar_end":
            start, end = stamp - dt.timedelta(minutes=minutes), stamp
        elif semantics == "minute_label" and minutes == 1:
            start, end = stamp - dt.timedelta(minutes=1), stamp + dt.timedelta(minutes=1)
        else:
            continue
        if now < end or (entry is not None and start < entry) or (entry is None and stamp.date().isoformat() <= buy_day):
            continue
        if stamp.date().isoformat() < buy_day:
            continue
        try:
            volume = float(get("volume"))
            if not math.isfinite(volume) or volume <= 0:
                continue
            close = float(get("price") if get("price") is not None else get("close"))
            low = get("low")
            high = get("high")
            observed = float(low) if low is not None else close
            if not all(math.isfinite(v) and v > 0 for v in (observed, close)) or observed > close:
                continue
            if high is not None and (not math.isfinite(float(high)) or float(high) < close):
                continue
        except (TypeError, ValueError, OverflowError):
            continue
        if observed <= stop:
            return {"observed_at": stamp.isoformat(timespec="seconds"), "completed_at": end.isoformat(timespec="seconds"),
                    "low": observed, "protection_price": stop, "source": str(get("source", "")),
                    "kind": "completed_minute_low" if low is not None else "completed_minute_close",
                    "execution_policy": "Arm persistent exit; fill only a later fresh executable quote, never this historical low or protection price."}
    return None


def completed_execution_rows(rows, code, now):
    """Strict raw 5m observations for order clocks, with dated market identity."""
    from minute_history import CN_ENDS, HK_5_ENDS
    allowed = HK_5_ENDS if code.startswith("hk") else CN_ENDS["5m"]
    result = []
    for row in rows or []:
        if row.get("code") != code or row.get("interval") != "5m" or row.get("timestamp_semantics") != "bar_end" or row.get("price_basis","raw")!="raw":
            continue
        stamp = observation_timestamp(row.get("date"))
        if (stamp is None or stamp.strftime("%Y-%m-%d %H:%M") != row.get("date")
                or stamp > now or stamp.weekday() >= 5 or stamp.strftime("%H:%M") not in allowed):
            continue
        try:
            volume = float(row["volume"])
            values = [float(row[k]) for k in ("open", "high", "low", "close")]
            op, hi, lo, cl = values
            if not all(math.isfinite(v) and v > 0 for v in values) or not lo <= min(op,cl) <= max(op,cl) <= hi:
                continue
            if not math.isfinite(volume) or volume <= 0:
                continue
        except (TypeError, ValueError, KeyError):
            continue
        result.append(row)
    return sorted({r["date"]: r for r in result}.values(), key=lambda r:r["date"])


def execution_bars_after(rows, code, after, now):
    base = observation_timestamp(after)
    if base is None:
        return []
    return [r for r in completed_execution_rows(rows, code, now) if observation_timestamp(r["date"]) > base]
