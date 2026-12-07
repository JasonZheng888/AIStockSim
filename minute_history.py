"""Anonymous, explicitly requested minute-history research (no account/cache IO).

All returned dates identify completed bar ENDS in UTC+08:00. A chart period is
not a recursive Chan level. Providers are never spliced together for a symbol.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
import hashlib
import json
import math
from statistics import median
import time

import requests

from trading_core.providers import eastmoney_secid
from trading_core.securities import normalize_code


LOCAL = timezone(timedelta(hours=8))
EASTMONEY_URL = "https://push2his.eastmoney.com/api/qt/stock/kline/get"
SINA_URL = "https://quotes.sina.cn/cn/api/json_v2.php/CN_MarketDataService.getKLineData"
YAHOO_URL = "https://query1.finance.yahoo.com/v8/finance/chart/"
# Public endpoint transport failures are shared across this process for five
# minutes. No config/cache files or credentials are consulted or persisted.
_eastmoney_backoff = (0.0, "")
CN_ENDS = {
    "5m": {f"{m // 60:02d}:{m % 60:02d}" for m in (*range(575, 691, 5), *range(785, 901, 5))},
    "30m": {"10:00", "10:30", "11:00", "11:30", "13:30", "14:00", "14:30", "15:00"},
    "60m": {"10:30", "11:30", "14:00", "15:00"},
}
HK_30_ENDS = {"10:00", "10:30", "11:00", "11:30", "12:00", "13:30", "14:00", "14:30", "15:00", "15:30", "16:00"}
HK_5_ENDS = {f"{m // 60:02d}:{m % 60:02d}" for m in (*range(575, 721, 5), *range(785, 961, 5))}
HK_60_GROUPS = {"10:30": ("10:00", "10:30"), "11:30": ("11:00", "11:30"),
                "12:00": ("12:00",), "14:00": ("13:30", "14:00"),
                "15:00": ("14:30", "15:00"), "16:00": ("15:30", "16:00")}


class MinuteHistoryError(RuntimeError):
    def __init__(self, message, attempts):
        super().__init__(message)
        self.attempts = attempts


def local_asof(value=None) -> datetime:
    if value is None:
        return datetime.now(LOCAL)
    if isinstance(value, str):
        value = datetime.fromisoformat(value)
    if isinstance(value, date) and not isinstance(value, datetime):
        value = datetime.combine(value, datetime.min.time())
    if not isinstance(value, datetime):
        raise ValueError("asof must be an ISO datetime/date or datetime object")
    return value.replace(tzinfo=LOCAL) if value.tzinfo is None else value.astimezone(LOCAL)


def _number(value):
    if isinstance(value, bool):
        raise ValueError("Boolean market value")
    value = float(value)
    if not math.isfinite(value):
        raise ValueError("Non-finite market value")
    return value


def validate_completed_bars(rows, code, interval, asof, *, amount_optional=False):
    """Reject malformed structure, and never join across invalid price rows."""
    cutoff = local_asof(asof)
    ends = (HK_5_ENDS if interval == "5m" else HK_30_ENDS) if code.startswith("hk") else CN_ENDS[interval]
    clean, invalid, future, zeros = [], [], [], []
    previous, prefix_discarded = None, 0
    for raw in rows:
        stamp = raw.get("date") if isinstance(raw, dict) else None
        try:
            when = datetime.strptime(str(stamp), "%Y-%m-%d %H:%M").replace(tzinfo=LOCAL)
            if when.strftime("%Y-%m-%d %H:%M") != stamp:
                raise ValueError("Non-canonical end timestamp")
            if previous is not None and when <= previous:
                raise ValueError("Duplicate/out-of-order end timestamp")
            previous = when
            if when > cutoff:
                future.append(stamp)
                continue
            if when.weekday() >= 5 or when.strftime("%H:%M") not in ends:
                raise ValueError("Timestamp outside verified session-end grid")
            values = {key: _number(raw[key]) for key in ("open", "high", "low", "close", "volume")}
            amount = None if amount_optional and raw.get("amount") is None else _number(raw["amount"])
            if min(values[key] for key in ("open", "high", "low", "close")) <= 0 or values["volume"] < 0 or (amount is not None and amount < 0):
                raise ValueError("Non-positive OHLC or negative volume/amount")
            if not values["low"] <= min(values["open"], values["close"]) <= max(values["open"], values["close"]) <= values["high"]:
                raise ValueError("OHLC containment violated")
            clean.append({"code": code, "date": stamp, **values, "amount": amount,
                          "interval": interval, "source": raw.get("source", ""),
                          "duration_minutes": int(interval[:-1]), "timestamp_semantics": "bar_end"})
            if values["volume"] == 0:
                zeros.append(stamp)
        except (KeyError, TypeError, ValueError, OverflowError) as exc:
            invalid.append({"date": stamp, "reason": str(exc)})
            prefix_discarded += len(clean)
            clean.clear()
    return clean, {"raw_rows": len(rows), "invalid_rows": invalid,
                   "valid_prefix_discarded": prefix_discarded,
                   "invalid_history_policy": "Keep only the valid suffix after the final malformed bar; no splicing.",
                   "excluded_unclosed_or_future": future, "zero_volume_timestamps": zeros,
                   "last_invalid_timestamp": invalid[-1]["date"] if invalid else None}


def aggregate_hk_60m(rows):
    """Aggregate actual 30m observations within each HK continuous session.

09:30–12:00 contains two hours plus a disclosed final 30m segment; afternoon
13:00–16:00 contains three hours. No bar crosses lunch or includes CAS prints.
    """
    days = {}
    for row in rows:
        days.setdefault(row["date"][:10], {})[row["date"][11:]] = row
    result, missing = [], []
    for day, observed in sorted(days.items()):
        for end, expected in HK_60_GROUPS.items():
            if not all(part in observed for part in expected):
                if any(part in observed for part in expected):
                    missing.append({"date": day + " " + end, "required_30m_ends": list(expected)})
                continue
            group = [observed[part] for part in expected]
            amounts = [item["amount"] for item in group]
            result.append({**group[0], "date": day + " " + end, "open": group[0]["open"],
                           "close": group[-1]["close"], "high": max(item["high"] for item in group),
                           "low": min(item["low"] for item in group), "volume": sum(item["volume"] for item in group),
                           "amount": sum(amounts) if all(item is not None for item in amounts) else None,
                           "interval": "60m", "duration_minutes": 30 * len(group),
                           "partial_session_bar": len(group) == 1,
                           "component_ends": [item["date"] for item in group]})
    return result, missing


def _download(session, endpoint, params):
    response = session.get(endpoint, params=params, headers={"User-Agent": "Mozilla/5.0"}, timeout=(6, 15))
    try:
        response.raise_for_status()
        content = response.content
        payload = json.loads(content)
        return payload, {"endpoint": endpoint, "request_params": params,
                         "raw_response_text": content.decode("utf-8"),
                         "raw_sha256": hashlib.sha256(content).hexdigest(),
                         "fetched_at": datetime.now(LOCAL).isoformat(timespec="seconds")}
    finally:
        close = getattr(response, "close", None)
        if callable(close):
            close()


def _eastmoney(session, code, interval, cutoff):
    params = {"secid": eastmoney_secid(code), "klt": interval[:-1], "fqt": "1", "lmt": "1000000",
              "beg": "19900101", "end": cutoff.strftime("%Y%m%d"),
              "fields1": "f1,f2,f3,f4,f5,f6", "fields2": "f51,f52,f53,f54,f55,f56,f57,f58,f59,f60,f61",
              "ut": "fa5fd1943c7b386f172d6893dbfba10b"}
    payload, metadata = _download(session, EASTMONEY_URL, params)
    if not isinstance(payload, dict):
        raise ValueError("Eastmoney returned a non-object minute response")
    data = payload.get("data") or {}
    if payload.get("rc") != 0 or not isinstance(data, dict) or not isinstance(data.get("klines"), list) or not data["klines"]:
        raise ValueError("Eastmoney returned empty/error minute history")
    rows = []
    for raw in data["klines"]:
        parts = str(raw).split(",")
        row = dict(zip(("date", "open", "close", "high", "low", "volume", "amount"), parts[:7]))
        row["source"] = "东方财富分钟K"
        rows.append(row)
    metadata.update(provider="Eastmoney", adjustment="qfq", adjustment_parameter="fqt=1",
                    source_timestamp_semantics="bar_end", volume_unit="provider_native",
                    name=data.get("name"), provider_total_bars=data.get("dktotal"),
                    warnings=["请求全可用分钟历史，实际返回范围以首末时间为准，不保证上市以来完整。",
                              "前复权使用供应商当前复权因子，不是历史时点复权库；成交量保留供应商原单位。"])
    return rows, metadata


def _sina(session, code, interval, cutoff):
    params = {"symbol": code, "scale": interval[:-1], "ma": "no", "datalen": "1970"}
    payload, metadata = _download(session, SINA_URL, params)
    if not isinstance(payload, list) or not payload:
        raise ValueError("Sina returned empty/error minute history")
    rows = []
    for raw in payload:
        row = dict(raw) if isinstance(raw, dict) else {}
        stamp = row.get("day", "")
        # Seconds must be exactly zero, not silently discarded.
        row["date"] = stamp[:-3] if isinstance(stamp, str) and len(stamp) == 19 and stamp.endswith(":00") else stamp
        row["source"] = "新浪分钟K（不复权）"
        rows.append(row)
    ratios = []
    for row in rows[-32:]:
        try:
            ratios.append(float(row["amount"]) / float(row["volume"]) / float(row["close"]))
        except (KeyError, ValueError, TypeError, ZeroDivisionError):
            continue
    metadata.update(provider="Sina", adjustment="none", source_timestamp_semantics="bar_end",
                    volume_unit="shares", amount_unit="CNY", requested_max_bars=1970,
                    unit_check_amount_over_volume_close_median=median(ratios) if ratios else None,
                    warnings=["新浪返回不复权价格，未伪装为前复权；不能与前复权日线拼接。",
                              "公开接口仅请求最近1970根，实际覆盖取返回首末；历史可能更短。",
                              "成交量为股，已以真实返回的成交额/量/价格比例约1交叉核验。"])
    return rows, metadata


def _yahoo_hk(session, code, interval, cutoff):
    symbol = str(int(code[2:])) + ".HK"
    if len(code[2:].lstrip("0")) < 4:
        symbol = code[2:].lstrip("0").zfill(4) + ".HK"
    endpoint = YAHOO_URL + symbol
    params = {"interval": interval, "range": "1mo" if interval == "5m" else "60d", "includePrePost": "false"}
    payload, metadata = _download(session, endpoint, params)
    if not isinstance(payload, dict) or not isinstance(payload.get("chart"), dict):
        raise ValueError("Yahoo returned a non-object chart response")
    result = payload["chart"].get("result") or []
    if not isinstance(result, list) or not result or not isinstance(result[0], dict):
        raise ValueError("Yahoo returned empty/error HK minute history")
    result = result[0]
    market = result.get("meta") or {}
    if not isinstance(market, dict) or market.get("exchangeTimezoneName") != "Asia/Hong_Kong" or market.get("dataGranularity") != interval:
        raise ValueError("Unexpected Yahoo timezone or interval")
    times = result.get("timestamp") or []
    quote = result["indicators"]["quote"][0]
    if not times or any(len(quote.get(key, [])) != len(times) for key in ("open", "high", "low", "close", "volume")):
        raise ValueError("Yahoo minute arrays have inconsistent length")
    rows, excluded = [], []
    for i, stamp in enumerate(times):
        start = datetime.fromtimestamp(stamp, LOCAL)
        minute = start.hour * 60 + start.minute
        values = {key: quote[key][i] for key in ("open", "high", "low", "close", "volume")}
        # The real API includes null lunch points and a separate 16:00 CAS
        # print. Neither is a new half-hour continuous trading bar.
        if not (570 <= minute < 720 or 780 <= minute < 960):
            excluded.append({"source_timestamp": start.isoformat(), "reason": "outside_continuous_session_or_closing_auction"})
            continue
        if all(value is None for value in values.values()):
            excluded.append({"source_timestamp": start.isoformat(), "reason": "no_provider_observation"})
            continue
        end = start + timedelta(minutes=int(interval[:-1]))
        stamp = end.strftime("%Y-%m-%d %H:%M") if start.second == 0 and start.microsecond == 0 else end.isoformat()
        rows.append({"date": stamp, **values, "amount": None,
                     "source": f"Yahoo港股{interval[:-1]}分钟（不复权）"})
    metadata.update(provider="Yahoo", adjustment="none", volume_unit="shares", amount_unit="HKD",
                    source_timestamp_semantics="bar_start", source_interval=interval, requested_range=params["range"],
                    provider_metadata=market, excluded_provider_points=excluded,
                    warnings=["Yahoo返回不复权分钟价；range=60d的真实覆盖以返回首末为准。",
                              f"源时间是bar起点，已加{interval[:-1]}分钟转成结束；午休空点与16:00独立收市竞价点已剔除。",
                              "数据可能延迟，按asof减15分钟保守剔除未完成末bar。",
                              "该源无成交额字段：amount=null，不用价格乘成交量杜撰成交额。"])
    return rows, metadata


def fetch_minute_history(code, interval="30m", *, session=None, asof=None):
    """Return (completed OHLCV dictionaries, JSON-friendly provenance metadata).

The caller owns a supplied Session. Otherwise a temporary Session is closed here.
Only two public providers are attempted; failures never substitute daily bars.
Hong Kong 60m uses real 30m source bars aggregated inside the morning/afternoon
sessions, including the labelled final 30m morning segment ending at 12:00.
    """
    global _eastmoney_backoff
    norm = normalize_code(code)
    if not norm or interval not in ("5m", "30m", "60m"):
        raise ValueError("Minute history requires a valid symbol and interval 5m, 30m or 60m")
    requested_cutoff = local_asof(asof)
    cutoff = min(requested_cutoff, datetime.now(LOCAL))
    own_session = session is None
    session = requests.Session() if own_session else session
    source_interval = "30m" if norm.startswith("hk") and interval == "60m" else interval
    attempts = []
    try:
        providers = ((_yahoo_hk,) if norm.startswith("hk") else (_sina,)) if interval == "5m" else (_eastmoney, _yahoo_hk if norm.startswith("hk") else _sina)
        for provider in providers:
            if provider is _eastmoney and time.monotonic() < _eastmoney_backoff[0]:
                attempts.append({"provider": "eastmoney", "status": "temporary_backoff",
                                 "error": _eastmoney_backoff[1], "backoff_seconds": 300})
                continue
            try:
                rows, metadata = provider(session, norm, source_interval, cutoff)
                completion_cutoff = cutoff - timedelta(minutes=15) if norm.startswith("hk") else cutoff
                bars, quality = validate_completed_bars(rows, norm, source_interval, completion_cutoff,
                                                        amount_optional=metadata["provider"] == "Yahoo")
                if not bars:
                    raise ValueError("No valid completed minute bars")
                if norm.startswith("hk") and interval == "60m":
                    bars, missing = aggregate_hk_60m(bars)
                    quality["incomplete_60m_groups_excluded"] = missing
                    metadata["aggregation"] = "30m grouped separately inside HK 09:30–12:00 and 13:00–16:00"
                    metadata["warnings"].append("港股上午2.5小时，60m序列含12:00结束的30分钟短段（duration_minutes=30）；不跨午休或竞价拼接。")
                if not bars:
                    raise ValueError("No complete aggregation groups")
                metadata.update(symbol=norm, code=norm, interval=interval,
                                asof=cutoff.isoformat(), requested_asof=requested_cutoff.isoformat(),
                                completed_asof=completion_cutoff.isoformat(),
                                timestamp_semantics="bar_end", timezone="UTC+08:00",
                                market="HK" if norm.startswith("hk") else "CN",
                                currency="HKD" if norm.startswith("hk") else "CNY",
                                first_date=bars[0]["date"], last_date=bars[-1]["date"], bars=len(bars),
                                quality=quality, provider_attempts=attempts,
                                coverage="Only the returned history; no imputed bars or earlier-history backfill.")
                if attempts:
                    metadata["warnings"].append("首选公开源请求失败，整段使用已标记的备用源，未混合价格/复权口径。")
                if quality["invalid_rows"]:
                    metadata["warnings"].append("存在无效分钟K；只保留最后无效K之后的有效后缀，原响应保留供审计。")
                return bars, metadata
            except (requests.RequestException, ValueError, KeyError, TypeError, OverflowError) as exc:
                if provider is _eastmoney and isinstance(exc, requests.RequestException):
                    _eastmoney_backoff = (time.monotonic() + 300, str(exc))
                attempts.append({"provider": provider.__name__.lstrip("_"), "error": str(exc)})
        raise MinuteHistoryError(f"{norm} {interval}公开分钟历史请求失败", attempts)
    finally:
        if own_session:
            session.close()
