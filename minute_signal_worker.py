"""Anonymous minute signals in a Qt worker; never mutate UI or accounts here."""
from __future__ import annotations
from datetime import datetime, timedelta
from hashlib import sha256
import json

from PySide6.QtCore import QThread, Signal

from chan_strategy import analyze_chan
from corporate_actions import prepare_prices, raw_signal_response
from corporate_action_catalog import actions_for_data, NAMES
from minute_history import fetch_minute_history, local_asof, validate_completed_bars


def aggregate_signal_bars(rows, code, interval):
    """Complete groups only; session periods are not recursive Chan levels."""
    if interval == "5m":
        return list(rows)
    if interval not in ("30m", "60m"):
        raise ValueError("Unsupported signal interval")
    size = int(interval[:-1])
    sessions = ((570, 720), (780, 960)) if code.startswith("hk") else ((570, 690), (780, 900))
    by_day = {}
    for row in rows:
        stamp = row["date"]
        by_day.setdefault(stamp[:10], {})[stamp[11:16]] = row
    result = []
    for day, observed in sorted(by_day.items()):
        for opening, closing in sessions:
            start = opening
            while start < closing:
                end = min(start + size, closing)
                ends = [f"{m//60:02}:{m%60:02}" for m in range(start + 5, end + 1, 5)]
                if all(e in observed for e in ends):
                    group = [observed[e] for e in ends]
                    values = [r.get("amount") for r in group]
                    result.append({**group[0], "date": day + " " + ends[-1], "open": group[0]["open"],
                                   "high": max(r["high"] for r in group), "low": min(r["low"] for r in group),
                                   "close": group[-1]["close"], "volume": sum(r["volume"] for r in group),
                                   "amount": sum(values) if all(v is not None for v in values) else None,
                                   "interval": interval, "duration_minutes": end-start,
                                   "partial_session_bar": end-start < size,
                                   "component_ends": [r["date"] for r in group]})
                start = end
    return result


def stable_minute_event(event, code, interval):
    """Clock identity independent of rolling-window centers/stroke indexes."""
    confirmed = str(event.get("confirmed_date") or "")
    kind = str(event.get("kind") or event.get("pattern") or event.get("signal") or "")
    return {**event, "signal_id": kind + "@" + confirmed, "interval": interval,
            "dispatch_identity": f"{code}:{interval}:{kind}:{confirmed}"}


def build_minute_snapshot(code, interval, mode, now, *, fetcher=fetch_minute_history):
    asof = local_asof(now)
    rows, metadata = fetcher(code, "5m", asof=asof)
    if metadata.get("code", code) != code or metadata.get("adjustment") not in (None, "none", "raw", "unadjusted"):
        raise ValueError("Minute source code/price basis is not verified raw execution data")
    if any(r.get("code", code) != code for r in rows):
        raise ValueError("Minute history contains another security")
    completion = local_asof(metadata.get("completed_asof", asof))
    completion = min(completion, asof)
    execution, quality = validate_completed_bars(rows, code, "5m", completion,
                                                amount_optional=metadata.get("provider") == "Yahoo")
    if not execution:
        raise ValueError("No completed raw 5m data")
    for row in execution:
        row["price_basis"] = "raw"
    actions, warnings = actions_for_data(code, "raw", execution[-1]["date"])
    signal5, prepared = prepare_prices(execution, actions)
    signal_rows = aggregate_signal_bars(signal5, code, interval)
    raw_rows = aggregate_signal_bars(execution, code, interval)
    if len(signal_rows) < 60:
        analysis = {"signal": "wait", "status": "insufficient_history", "reason": f"仅{len(signal_rows)}根已完成{interval}K，需至少60根；不会缩短周期替代历史。", "signals": []}
    else:
        analysis = analyze_chan(signal_rows, mode=mode, confirmation="retest")
    # Only confirmations on the newest completed signal bar are newly emitted.
    # A previously observed sell intent/order has its own persistent lifecycle.
    converted = dict(analysis)
    latest = signal_rows[-1]["date"] if signal_rows else ""
    new_events = [e for e in analysis.get("signals", []) if e.get("confirmed_date") == latest
                  and str(e.get("confirmed_date") or "")[:10] == asof.date().isoformat()]
    converted["signals"] = new_events
    if signal_rows:
        converted = raw_signal_response(converted, signal_rows[-1], raw_rows[-1])
        converted["signals"] = [stable_minute_event(e, code, interval) for e in converted["signals"]]
    return {"code": code, "interval": interval, "mode": mode, "asof": asof.isoformat(),
            "last_bar": latest, "bars": len(signal_rows), "raw_execution_rows": execution,
            "signal_rows": signal_rows, "analysis": converted,
            "warnings": list(metadata.get("warnings", [])) + warnings,
            "data_quality": quality, "source": metadata.get("provider", "public"),
            "source_metadata": metadata, "past_effective_actions": prepared,
            "input_identity": sha256(json.dumps(execution, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()).hexdigest(),
            "scope": "Existing retest stroke proxy; selected timeframe is not a recursive Chan level."}


class MinuteSignalWorker(QThread):
    completed = Signal(object)
    progress = Signal(str)

    def __init__(self, codes, interval, mode, now=None, parent=None):
        super().__init__(parent)
        self.codes, self.interval, self.mode = list(codes), interval, mode
        self.asof = local_asof(now)

    def run(self):
        results, errors = {}, {}
        for index, code in enumerate(self.codes):
            if self.isInterruptionRequested():
                break
            self.progress.emit(f"后台获取已完成分钟K：{index+1}/{len(self.codes)} {code} {NAMES.get(code,'')}")
            try:
                results[code] = build_minute_snapshot(code, self.interval, self.mode, self.asof)
            except Exception as exc:
                errors[code] = str(exc)
        self.completed.emit({"interval": self.interval, "mode": self.mode, "results": results, "errors": errors,
                             "interrupted": self.isInterruptionRequested()})
