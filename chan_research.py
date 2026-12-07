"""Read-only explanations of the selected Chan stroke confirmation policy.

The end date is applied before analysis.  The start date only selects events;
earlier completed bars remain available to form the structures.  Nothing here
changes the selected policy's confirmation times or places an order.
"""

from __future__ import annotations

from collections import Counter
from copy import deepcopy
from datetime import date
from statistics import median

from chan_strategy import _bar_timestamp, analyze_chan


_KINDS = (
    "first_buy", "second_buy", "third_buy", "first_sell", "second_sell",
    "third_sell", "range_divergence_sell",
)


def _iso_day(value: str | None, name: str) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError(f"{name} must be an ISO date (YYYY-MM-DD)")
    try:
        parsed = date.fromisoformat(value)
    except ValueError as exc:
        raise ValueError(f"{name} must be an ISO date (YYYY-MM-DD)") from exc
    if parsed.isoformat() != value:
        raise ValueError(f"{name} must be an ISO date (YYYY-MM-DD)")
    return value


def build_chan_research(
    bars: list[dict], mode: str = "third_buy", start: str | None = None,
    end: str | None = None, interval: str = "1d",
    *, confirmation: str = "legacy", model: str = "stroke_proxy",
    completion_policy: str = "first_completed_return",
) -> dict:
    """Return JSON-friendly structural diagnostics from ``analyze_chan``.

    Input must be completed OHLC bars of one market/interval in chronological
    order. ``interval`` is 1d, 30m or 60m; minute bars retain HH:MM labels.
    ``start`` and ``end`` are inclusive ISO dates covering the entire day.
    Events are selected by confirmation
    date, never by their earlier pivot date. ``confirmation_lag_bars`` counts
    actual input bars after the pivot through confirmation, not calendar days.
    It is not a promise that the still-forming endpoint cannot extend later.

    Invalid date/window arguments raise ValueError. Other invalid market data
    retain the strategy's ``data_error`` status and cannot produce signals.
    Diagnostics describe directly observed state, not hypothetical rejected
    trades. No account, cash, market calendar, or quote is accessed.
    """
    start = _iso_day(start, "start")
    end = _iso_day(end, "end")
    if interval not in ("1d", "5m", "30m", "60m"):
        raise ValueError("interval must be 1d, 5m, 30m or 60m")
    period_label = {"1d": "日", "5m": "5分钟", "30m": "30分钟", "60m": "60分钟"}[interval]

    def display_text(value):
        if interval == "1d":
            return value
        return (value.replace("日线", period_label).replace("日K", period_label + "K")
                .replace("今天没有新确认", "当前K线没有新确认")
                .replace("分型极值日不是可交易确认日", "分型极值时刻不是可交易确认时刻"))

    if start and end and start > end:
        raise ValueError("start must not be later than end")
    cutoff_rows = []
    for row in bars:
        if not isinstance(row, dict):
            raise ValueError("each bar must be a dictionary")
        timestamp = _bar_timestamp(row.get("date"))
        if (len(timestamp) == 10) != (interval == "1d"):
            raise ValueError("bar timestamp granularity does not match interval")
        if end is None or timestamp[:10] <= end:
            cutoff_rows.append(row)
    if model == "recursive_completed_subset":
        from chan_recursive import analyze_recursive_chan
        analysis = analyze_recursive_chan(cutoff_rows, mode=mode, precision=interval,
                                          completion_policy=completion_policy)
        confirmation = analysis["confirmation"]
    elif model == "stroke_proxy":
        analysis = analyze_chan(cutoff_rows, mode=mode, confirmation=confirmation)
    else:
        raise ValueError("unknown research model")
    structures = analysis.get("structures") or {}
    strokes = structures.get("strokes", [])
    centers = structures.get("centers", [])
    last_bar = cutoff_rows[-1]["date"] if cutoff_rows else None
    indices = {row["date"]: index for index, row in enumerate(cutoff_rows)}

    def with_lag(event):
        result = deepcopy(event)
        if "reason" in result:
            result["reason"] = display_text(result["reason"])
        pivot = indices.get(event.get("pivot_date"))
        confirmed = indices.get(event.get("confirmed_date"))
        result["confirmation_lag_bars"] = (
            confirmed - pivot if pivot is not None and confirmed is not None else None
        )
        return result

    history = analysis.get("signal_history", [])
    in_window = lambda event: (not start or event["confirmed_date"][:10] >= start) and (not end or event["confirmed_date"][:10] <= end)
    events = [with_lag(event) for event in history if in_window(event)]
    counts = Counter(event["kind"] for event in events)
    lags = [event["confirmation_lag_bars"] for event in events if event["confirmation_lag_bars"] is not None]
    locked = sum(not stroke.get("provisional", False) for stroke in strokes)
    tail = len(strokes) - locked
    diagnostics = []

    def note(code, message, scope="structure", **evidence):
        diagnostics.append({"code": code, "message": display_text(message), "scope": scope, "evidence": evidence})

    if model == "recursive_completed_subset":
        levels = analysis.get("levels", [])
        note("recursive_completed_supply", "各递归层只使用真正已完成且连续的下级走势；基础线段是精度原子，不能当作已完成盘整。", "model_scope",
             segments=len(structures.get("segments", [])), completed_by_level=[len(level["completed"]) for level in levels])
        if completion_policy == "first_completed_return":
            note("first_return_completion_partition", "单中枢盘整在任一方向首次完整回试不回中枢时确认完成；趋势延续单独观察，不合并或改写已供给的盘整，也不重复作为上级输入。仍是公开的有限分解子集。", "model_scope", completion_scope=analysis.get("scope"))
        else:
            note("conservative_completion_partition", "旧对照保留趋势延续分解：顺势破坏后的父走势暂缓封口。可能漏点或迟点，不是原书要求盘整必须反向破坏。", "model_scope", completion_scope=analysis.get("scope"))
        note("completed_first_lower_return", "二买、三买必须有第一次完整下级回试；当前交易观察L1，K线周期不等于递归级别。", "configuration", signal_level=analysis.get("signal_level"))
        if not analysis.get("signals"):
            note("no_new_recursive_confirmation", analysis["reason"], "confirmation", date=last_bar)
        if analysis["status"] == "data_error":
            note("data_error", analysis["reason"], "data")
    elif analysis["status"] == "data_error":
        note("data_error", analysis["reason"], "data")
    else:
        if len(cutoff_rows) < 3:
            note("insufficient_raw_bars", "少于3根已收盘日K，尚不足以形成三K分型。", "data", bars=len(cutoff_rows))
        if not strokes:
            note("no_accepted_stroke", "尚无通过严格分型间距和高低位置检查的笔；发现分型不等于已经成笔。", fractals=len(structures.get("fractals", [])))
        if locked < 3:
            note("fewer_than_three_locked_strokes", "不足3根锁定笔，当前规则尚不能建立三笔中枢代理；末笔仍可延伸。", locked_strokes=locked, provisional_strokes=tail)
        if not centers:
            note("no_confirmed_center", "尚未形成已确认的三锁定笔重叠中枢代理，三买缺少已建立的参照中枢。", centers=0)
        else:
            active = centers[-1]
            state = active["state"]
            evidence = {"center_id": active["id"], "state": state, "low": active["low"], "high": active["high"]}
            if state == "awaiting_pullback_up":
                note("awaiting_first_upward_retest", "已识别向上离开中枢，正在等待首次回试成笔、底分型右侧收盘确认及低点不回入中枢。", **evidence)
            elif state == "awaiting_pullback_down":
                note("awaiting_first_downward_retest", "当前为向下离开中枢后的反抽等待状态，尚未确认当前中枢的三买。", **evidence)
            elif state == "seeking_departure":
                note("seeking_center_departure", "当前中枢尚在寻找有效离开及首次回试；单纯价格突破不等于三买已经确认。", **evidence)
            elif state.startswith("broken_"):
                message = ("最近中枢的首次回试结构候选已记录；候选不等于可执行买点，后续回探确认状态独立记录。"
                           if confirmation == "retest" else "最近中枢的首次回试事件已确认并记录，不因后续刷新重复产生同一结构事件。")
                note("center_event_already_confirmed", message, **evidence)
            if active.get("failed_retests", 0):
                note("retests_returned_into_center", "该中枢已有回试进入重叠区，未构成当次三买或三卖；这个次数不是未成交委托数。", failed_retests=active["failed_retests"], center_id=active["id"])
        if not analysis.get("signals"):
            note("no_new_confirmation_on_last_bar", "最后一根已收盘日K没有新增确认事件；这不等于此前区间没有买点或此前委托未成交。", "confirmation", date=last_bar)
    enabled = ["third_buy"]
    if mode in ("second_third", "first_second_third"):
        enabled.insert(0, "second_buy")
    if mode == "first_second_third":
        enabled.insert(0, "first_buy")
    if analysis["status"] != "data_error":
        note("configured_buy_types", "本模式只统计并发出已启用类别的买入事件；切换模式不改变严格笔或中枢的定义。", "configuration", mode=mode, enabled=enabled, disabled=[kind for kind in _KINDS[:3] if kind not in enabled])
        if confirmation == "retest":
            note("failed_retest_confirmation_policy", "原买入分型先记为候选；其后完整三标准K底分型未触及原保护低点且右侧K收盘高于中间K高点，才发可执行买入。原卖点不延后；这是工程化回探失败子集，尚非递归次级别完成。", "configuration", confirmation=confirmation)
            summary = analysis.get("confirmation_summary", {})
            if summary.get("pending"):
                note("buy_candidates_pending", "有原结构买入候选尚未通过后续回探失败确认；候选数不是待成交委托数。", "confirmation", count=summary["pending"])
            if summary.get("invalidated"):
                note("buy_candidates_invalidated", "曾有买入候选在后续确认前触及或跌破原保护低点，已取消；不是买入后止损交易数。", "confirmation", count=summary["invalidated"])
    pending = deepcopy(structures.get("segment_pending") or {})
    if pending.get("status", "").startswith("pending_"):
        note("segment_diagnostic_pending", pending.get("reason", "线段诊断待定。") +
             (" 递归模型需要真实完成线段供给，待定段不形成上级走势。" if model == "recursive_completed_subset" else
              " 线段诊断当前不参与买卖条件，不是买入被拦截的原因。"), "model_scope", status=pending["status"])
    if model == "stroke_proxy":
        note("proxy_level_not_recursive", "中枢、A/C进出段及背驰仍是笔级代理，未验证已完成的次级别走势类型；不能称为完整递归缠论。", "model_scope")
        note("macd_zero_axis_evidence_only", "zero_axis_crossed_in_center仅记录中枢对应区间DIF是否跨0，不代表DIF和DEA均已回拉0轴附近，也不是买入门槛。", "model_scope")

    divergences = [item for item in analysis.get("divergence_history", []) if in_window(item)]
    candidate_events = [with_lag(event) for event in analysis.get("candidate_history", []) if in_window(event)]
    confirmation_events = [deepcopy(event) for event in analysis.get("confirmation_history", []) if in_window(event)]
    for event in confirmation_events:
        if "reason" in event:
            event["reason"] = display_text(event["reason"])
    return {
        "schema_version": 1, "research_only": True, "strategy": display_text(analysis.get("strategy", "")),
        "status": analysis["status"], "mode": mode, "interval": interval, "confirmation": confirmation,
        "model": model, "completion_scope": analysis.get("scope"),
        "actual_model": analysis.get("model", model),
        "completion_policy": analysis.get("completion_policy") if model == "recursive_completed_subset" else None,
        "recursive_levels": deepcopy(analysis.get("levels", [])),
        "confirmation_summary": deepcopy(analysis.get("confirmation_summary", {})),
        "candidates": {"total": len(candidate_events), "events": candidate_events,
                       "transitions": confirmation_events,
                       "transition_counts": dict(Counter(event["status"] for event in confirmation_events)),
                       "pending_at_end": [with_lag(event) for event in analysis.get("pending_candidates", [])],
                       "summary_scope": "all_available_warmup_and_window_bars_through_end"},
        "window": {"start": start, "end": end, "first_bar": cutoff_rows[0]["date"] if cutoff_rows else None,
                   "last_bar": last_bar, "warmup_bars": sum(bool(start and row["date"][:10] < start) for row in cutoff_rows),
                   "interval_bars": sum(not start or row["date"][:10] >= start for row in cutoff_rows)},
        "data": {"input_bars": len(bars), "excluded_after_end": len(bars) - len(cutoff_rows),
                 "bars": analysis.get("bar_count", 0), "standard_bars": analysis.get("standard_bar_count", 0),
                 "completed_daily_bars_required": interval == "1d", "completed_bars_required": True},
        "structures": {"fractals": len(structures.get("fractals", [])), "strokes": len(strokes),
                       "locked_strokes": locked, "provisional_strokes": tail, "center_count": len(centers),
                       "center_states": dict(Counter(center["state"] for center in centers)),
                       "centers": [{key: deepcopy(center.get(key)) for key in (
                           "id", "low", "high", "confirmed_date", "state", "failed_retests", "source_strokes",
                           "departure_date", "break_confirmed_date")} for center in centers],
                       "segments": len(structures.get("segments", [])), "segment_pending": pending,
                       "segment_scope": structures.get("segment_scope", "standard_feature_with_gap_subset"),
                       "completed_movements": len(structures.get("movements", []))},
        "signals": {"by_kind": {kind: counts[kind] for kind in _KINDS}, "total": len(events),
                    "buy_count": sum(event["signal"] == "buy" for event in events),
                    "sell_count": sum(event["signal"] == "sell" for event in events),
                    "events": events, "confirmation_lag_bars": {
                        "unit": "input_bars", "interval": interval,
                        "count": len(lags), "minimum": min(lags) if lags else None,
                        "median": median(lags) if lags else None, "maximum": max(lags) if lags else None}},
        "divergences": {"count": len(divergences), "by_kind": dict(Counter(item.get("kind", "recursive_divergence") for item in divergences))},
        "latest": {"bar_date": last_bar, "signal": analysis["signal"], "reason": display_text(analysis["reason"]),
                   "current_signals": [with_lag(event) for event in analysis.get("signals", [])],
                   "last_confirmation": with_lag(history[-1]) if history else None,
                   "interval_last_confirmation": events[-1] if events else None},
        "diagnostics": diagnostics,
        "warnings": [display_text(message) for message in analysis.get("warnings", [])] + [
            "统计日期按确认日；起始日前的数据保留用于形成结构，截止日之后的数据不参与分析。",
            "信号数量和确认延迟不等于成交数量、投资收益或策略准确率。",
            f"{period_label}K极值到确认时刻的间隔以输入K根数计，包含右侧确认与包含处理；不以未来最低价回填交易。",
            "K线周期不等同于递归走势级别；独立回测研究不改变盯盘自动交易设置。",
        ],
    }
