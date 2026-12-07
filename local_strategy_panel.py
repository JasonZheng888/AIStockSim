"""Local Chan-inspired candidates, with explicit data/risk/execution stages."""
from __future__ import annotations

import datetime as dt
import math
import os
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QCheckBox, QComboBox, QGroupBox, QHBoxLayout,
    QHeaderView, QLabel, QPushButton, QSpinBox, QTableWidget, QTableWidgetItem, QVBoxLayout)

from chan_strategy import analyze_chan
from local_strategy_runtime import completed_bars, next_session, order_quantity, quote_freshness_error, session_close
from local_strategy_runtime import (observation_timestamp, execution_bars_after,
                                    intraday_stop_observation, pending_lot_distributions)
from strategy_backtest_ui import BacktestSettingsWidget, BacktestWorker


def selected_interval(panel):
    control = getattr(panel, "interval", None)
    return control.currentData() if control is not None else "1d"


def automatic_event_id(panel, row):
    return ((panel.mode.currentData()+":") if selected_interval(panel)=="1d" else "minute:") + str(row.get("local_signal_id"))


def local_buy_expiry(confirmed_date, code, calendar):
    first = next_session(confirmed_date, code, calendar)
    second = next_session(first, code, calendar)
    return session_close(second, code, calendar) + dt.timedelta(minutes=5)


def buy_protection_error(signal, quote, completed_rows):
    """Only known quotes and completed bars can invalidate a local entry."""
    try:
        protection = float(signal.get("stop_price") or 0)
    except (TypeError, ValueError):
        protection = 0
    if not math.isfinite(protection) or protection <= 0:
        return "买点缺少有效保护价，等待完整结构确认"
    if quote is not None and float(quote.price) <= protection:
        return f"当前报价已触及或跌破买点保护价 {protection:.3f}，不再入场"
    confirmed = str(signal.get("confirmed_date") or "")
    if confirmed:
        broken = next((row for row in completed_rows if str(row["date"]) > confirmed
                       and float(row["low"]) <= protection), None)
        if broken:
            return f"确认后 {broken['date']} 已收盘 K 线触及或跌破买点保护价 {protection:.3f}，原买点已失效"
    return None


def describe_evidence(evidence, interval="1d"):
    if not isinstance(evidence, dict) or not evidence:
        return ""
    parts = []
    if evidence.get("classification"):
        parts.append({"trend": "趋势背驰", "range": "盘整背驰"}.get(evidence["classification"], "背驰观察")
                     + ("（日线笔级代理）" if interval=="1d" else f"（{interval}笔级代理）"))
    for key, title in (("center_band", "中枢重叠区间"), ("center_range", "中枢完整波动"),
                       ("previous_center_range", "前一中枢波动"), ("entry_dates", "进入笔日期"), ("exit_dates", "离开笔日期")):
        value = evidence.get(key)
        if isinstance(value, (tuple, list)) and value:
            parts.append(title + "：" + " 至 ".join(f"{v:.3f}" if isinstance(v, (int, float)) else str(v) for v in value))
    if evidence.get("area_ratio") is not None:
        parts.append(f"离开 / 进入笔 MACD 同向柱面积：{evidence['area_ratio']:.1%}")
    for key, title in (("base_date", "转折底日期"), ("base_price", "转折底价"), ("rebound_date", "反弹顶日期"),
                       ("anchor_date", "一类点极值日"), ("anchor_confirmed_date", "一类点确认日"), ("anchor_price", "一类点价格")):
        if evidence.get(key) is not None:
            parts.append(f"{title}：{evidence[key]}")
    if evidence.get("confirmation"):
        parts.append(("右侧日 K" if interval=="1d" else f"右侧{interval} K")+"已完成；次级别走势完成尚未验证")
    return "；".join(parts)


POINT_NAMES = {
    "first_buy": "一买代理", "second_buy": "二买代理", "third_buy": "三买代理",
    "first_sell": "一卖代理", "second_sell": "二卖代理", "third_sell": "三卖代理",
    "range_divergence_sell": "盘整背驰退出",
}
CENTER_STATES = {
    "seeking_departure": "等待离开", "awaiting_pullback_up": "向上离开，等待回试",
    "awaiting_pullback_down": "向下离开，等待回抽", "broken_up": "向上离开已确认",
    "broken_down": "向下离开已确认", "superseded_up": "上移后已替换",
    "superseded_down": "下移后已替换",
}


def structure_observation(analysis, signal_bar, interval):
    """Read the current center and observations from the existing strategy run."""
    centers = (analysis.get("structures") or {}).get("centers") or []
    price_basis = "前复权日线" if interval == "1d" else "已生效公司行动校正的分析价"
    center = None
    if centers:
        latest = centers[-1]
        low, high = latest["low"], latest["high"]
        price = (signal_bar or {}).get("close")
        location = None
        if price is not None:
            location = "中枢下方" if price < low else "中枢上方" if price > high else "中枢内"
        center = {
            "kind": latest.get("kind", "stroke_proxy"),
            "low": low, "high": high, "location": location,
            "state": latest["state"], "state_label": CENTER_STATES.get(latest["state"], "观察中"),
            "formed_at": latest.get("confirmed_date"),
            "price_basis": price_basis,
        }

    pending = analysis.get("pending_candidates") or []
    observations = analysis.get("observations") or []
    observation = None
    if pending:
        latest = pending[-1]
        observation = {
            "kind": latest.get("kind"),
            "label": POINT_NAMES.get(latest.get("kind"), "买入") + "候选",
            "observed_at": latest.get("candidate_confirmed_date"),
            "reason": analysis.get("reason"),
            "invalidation_price": latest.get("stop_price"),
            "price_basis": price_basis,
        }
    elif observations:
        latest = observations[-1]
        observation = {
            "kind": latest.get("kind"),
            "label": "背驰观察",
            "observed_at": latest.get("confirmed_date"),
            "reason": latest.get("reason"),
        }
    elif center and center["state"].startswith("awaiting_"):
        observation = {
            "kind": center["state"],
            "label": center["state_label"],
            "observed_at": (signal_bar or {}).get("date"),
            "reason": analysis.get("reason"),
        }
    return {"analysis_status": analysis.get("status"), "analysis_reason": analysis.get("reason"),
            "center": center, "observation": observation}


def structure_overview(row):
    """Keep a candidate, an observed confirmation and a lot exit distinct."""
    interval = row["interval"]
    summary = row.get("structure_summary") or {}
    status = summary.get("analysis_status")
    observation = summary.get("observation")
    confirmed = None
    try:
        stop = float(row.get("stop_price") or 0)
    except (ValueError, TypeError):
        stop = None
    if stop is not None and (stop <= 0 or not math.isfinite(stop)):
        stop = None
    if row.get("pattern") == "结构失效退出":
        state, label = "protection_triggered", "持仓保护价触发"
    elif (row.get("status") == "confirmed" and row.get("signal") in ("buy", "sell")
          and row.get("confirmed_date")):
        current = row["confirmed_date"] == row.get("last_bar")
        label = POINT_NAMES.get(row.get("kind")) or row.get("pattern") or "结构点"
        confirmed = {
            "kind": row.get("kind"), "label": label, "side": row["signal"],
            "confirmed_at": row["confirmed_date"], "on_latest_bar": current,
            "invalidation_price": stop,
        }
        if current:
            state, label = "confirmed", "已确认 · " + label
        elif observation:
            state, label = "observation", observation["label"]
        else:
            state, label = "historical_confirmation", "上次确认 · " + label
    elif observation:
        state, label = "observation", observation["label"]
    else:
        state, label = {
            "fetching": ("waiting_for_data", "等待分钟数据"),
            "insufficient_history": ("insufficient_history", "数据不足"),
            "insufficient_data": ("insufficient_history", "数据不足"),
            "data_error": ("data_error", "行情数据异常"),
            "invalid_data": ("data_error", "行情数据异常"),
            "forming_structure": ("forming_structure", "结构形成中"),
        }.get(status, ("observation", "等待结构确认"))
    invalidation = None
    if state == "observation" and observation and observation.get("invalidation_price") is not None:
        invalidation = {"price": observation["invalidation_price"], "applies_to": "未确认候选",
                        "price_basis": observation["price_basis"]}
    elif stop is not None and state in ("confirmed", "historical_confirmation", "protection_triggered"):
        applies_to = {"confirmed": "已确认结构点", "historical_confirmation": "上一确认结构点",
                      "protection_triggered": "已触发批次"}[state]
        invalidation = {"price": stop, "applies_to": applies_to, "price_basis": "策略保护价"}
    return {
        "code": row["code"], "name": row["name"], "interval": interval,
        "model": "chan_daily_stroke_proxy_v2" if interval == "1d" else "chan_minute_stroke_proxy_v2",
        "last_completed_bar": row.get("last_bar") or None, "state": state, "state_label": label,
        "center": summary.get("center"), "observation": observation, "confirmed": confirmed,
        "invalidation": invalidation,
        "execution_stage": row.get("stage"), "eligible": bool(row.get("eligible")),
        "reason": row.get("reason"), "analysis_reason": summary.get("analysis_reason"),
    }


class LocalStrategyPanel(QGroupBox):
    def __init__(self, window):
        super().__init__("缠论结构 · 本地盯盘实验策略", window)
        self.host = window
        self.rows = []
        self._analysis_cache = {}
        self._refreshing = False
        self._minute_snapshots = {}
        self.signal_worker = None
        self._last_minute_request = None
        layout = QVBoxLayout(self)
        hint = QLabel("包含处理 → 分型 → 严格笔 → 笔中枢代理 → 后续回试确认。可选择日线或分钟盯盘，只使用已完成K线；"
                      "一、二、三类买卖点均为笔结构近似，尚未实现递归线段中枢和多级别联立。无需 AI API。")
        hint.setWordWrap(True)
        layout.addWidget(hint)
        controls = QHBoxLayout()
        self.interval = QComboBox()
        for title, value in (("日线盯盘", "1d"), ("5分钟盯盘", "5m"), ("30分钟结构 / 5分钟执行", "30m"), ("60分钟结构 / 5分钟执行", "60m")):
            self.interval.addItem(title, value)
        saved_interval = window.store.strategy_config().get("local_interval", "1d")
        self.interval.setCurrentIndex(max(0,self.interval.findData(saved_interval)))
        self.interval.currentIndexChanged.connect(self._save_settings)
        controls.addWidget(self.interval)
        self.mode = QComboBox()
        self.mode.addItem("仅三买代理", "third_buy")
        self.mode.addItem("二买 + 三买代理", "second_third")
        self.mode.addItem("一买 + 二买 + 三买代理", "first_second_third")
        selected = window.store.strategy_config().get("local_mode", "first_second_third")
        self.mode.setCurrentIndex(max(0, self.mode.findData(selected)))
        self.mode.currentIndexChanged.connect(self._save_settings)
        controls.addWidget(self.mode)
        self.automatic = QCheckBox("自动提交本地模拟委托")
        self.automatic.setChecked(bool(window.store.strategy_config().get("local_auto_submit", False)))
        self.automatic.toggled.connect(self._save_settings)
        controls.addWidget(self.automatic)
        controls.addStretch(1)
        submit = QPushButton("提交选中模拟委托")
        submit.clicked.connect(self.submit_selected)
        controls.addWidget(submit)
        layout.addLayout(controls)
        self.state = QLabel()
        self.state.setWordWrap(True)
        layout.addWidget(self.state)
        self.table = QTableWidget(0, 9)
        self.table.setHorizontalHeaderLabels(["代码 / 名称", "周期 / 模型", "最近笔中枢", "结构点 / 观察", "确认时间", "失效价", "数量", "委托阶段", "说明"])
        self.table.setEditTriggers(QTableWidget.NoEditTriggers)
        self.table.setSelectionBehavior(QTableWidget.SelectRows)
        self.table.setSelectionMode(QTableWidget.SingleSelection)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.Interactive)
        self.table.horizontalHeader().setStretchLastSection(True)
        for col, width in enumerate((134, 82, 129, 141, 122, 83, 54, 135, 330)):
            self.table.setColumnWidth(col, width)
        self.table.setMinimumHeight(310)
        self.table.verticalHeader().setDefaultSectionSize(44)
        layout.addWidget(self.table)
        self.detail = QLabel("选择股票查看完整的结构与执行说明。")
        self.detail.setWordWrap(True)
        self.detail.setMinimumHeight(44)
        layout.addWidget(self.detail)
        self.table.itemSelectionChanged.connect(self.show_selected_detail)
        quantity_row = QHBoxLayout()
        self.quantity_label = QLabel("选中股票的每笔买入股数：")
        quantity_row.addWidget(self.quantity_label)
        self.quantity_input = QSpinBox()
        self.quantity_input.setRange(1, 2147483647)
        self.quantity_input.setEnabled(False)
        self.quantity_input.valueChanged.connect(self._save_quantity)
        quantity_row.addWidget(self.quantity_input)
        quantity_note = QLabel("默认一个最小申报单位，可修改；手工提交、自动提交和回测共用此数量。")
        quantity_note.setWordWrap(True)
        quantity_row.addWidget(quantity_note, 1)
        layout.addLayout(quantity_row)
        self.backtest_settings = BacktestSettingsWidget(window.store.data.get("backtest_settings"), self)
        self.backtest_settings.settings_changed.connect(self._save_backtest_settings)
        layout.addWidget(self.backtest_settings)
        self.backtest_hint = QLabel("回测使用相同信号函数和上方每笔股数：确认后最早下一根 K 线成交，买单有效期与卖出重新报价由所选研究参数决定。"
                                    "A 股卖出仍按交易日期执行 T+1；结果不等同当前账户。")
        self.backtest_hint.setWordWrap(True)
        layout.addWidget(self.backtest_hint)
        backtest_row = QHBoxLayout()
        self.run_button = QPushButton("开始回测当前自选")
        self.run_button.clicked.connect(self.start_backtest)
        backtest_row.addWidget(self.run_button)
        self.cancel_button = QPushButton("取消回测")
        self.cancel_button.setEnabled(False)
        self.cancel_button.clicked.connect(self.cancel_backtest)
        backtest_row.addWidget(self.cancel_button)
        self.open_button = QPushButton("打开最近回测报告")
        self.open_button.clicked.connect(self.open_backtest)
        backtest_row.addWidget(self.open_button)
        backtest_row.addStretch(1)
        layout.addLayout(backtest_row)
        self.worker = None
        self._update_backtest_labels()

    def _save_settings(self, *_args):
        cfg = self.host.store.strategy_config()
        cfg["local_mode"] = self.mode.currentData()
        cfg["local_auto_submit"] = self.automatic.isChecked()
        cfg["local_interval"] = selected_interval(self)
        self.host.store.save()
        self.refresh_rows()
        if selected_interval(self) != "1d":
            self.request_minute_refresh(force=True)

    def _calendar(self):
        from StockTradingSim import load_trading_calendar
        return load_trading_calendar()

    def _save_quantity(self, value):
        index = self.table.currentRow()
        if self._refreshing or not 0 <= index < len(self.rows):
            return
        code = self.rows[index]["code"]
        self.host.store.strategy_config().setdefault("local_order_quantities", {})[code] = value
        self.host.store.save()
        self.refresh_rows()

    def _candidate(self, code, now, calendar):
        from StockTradingSim import is_tradable_security, trading_time_error
        host = self.host
        quote = host.quote_cache.get(code)
        interval = selected_interval(self)
        if interval == "1d":
            rows, data_warnings = completed_bars(host.daily_kline_dicts(code), code, now, calendar)
        else:
            snapshot = getattr(self,"_minute_snapshots",{}).get(code,{})
            if snapshot.get("interval")!=interval or snapshot.get("mode")!=self.mode.currentData():
                snapshot={}
            rows = [r for r in snapshot.get("raw_execution_rows",[]) if r.get("code")==code and
                    observation_timestamp(r.get("date")) is not None and observation_timestamp(r["date"])<=now]
            data_warnings = list(snapshot.get("warnings",[]))
        mode = self.mode.currentData()
        if interval == "1d":
            key = ("retest", mode, tuple((b["date"], b["open"], b["high"], b["low"], b["close"]) for b in rows))
            cached = self._analysis_cache.get(code)
            if not cached or cached[0] != key:
                try:
                    analysis = analyze_chan(rows, mode=mode, confirmation="retest")
                except (ValueError, TypeError, KeyError) as exc:
                    analysis = {"signal": "wait", "status": "invalid_data", "reason": f"结构数据异常：{exc}"}
                self._analysis_cache[code] = (key, analysis)
            analysis = self._analysis_cache[code][1]
        else:
            analysis = snapshot.get("analysis") or {"signal":"wait","status":"fetching","reason":"分钟历史由后台获取，等待已完成K线；不使用日线替代。"}
        item = {k: v for k, v in analysis.items() if k not in ("structures", "signal_history")}
        structures = analysis.get("structures") or {}
        signal_rows = rows if interval == "1d" else snapshot.get("signal_rows") or []
        item["structure_summary"] = {
            "fractals": len(structures.get("fractals", [])), "strokes": len(structures.get("strokes", [])),
            "centers": len(structures.get("centers", [])), "segments": len(structures.get("segments", [])),
            "pending": (structures.get("segment_pending") or {}).get("reason") or "等待锁定笔及标准特征序列分型确认。",
            **structure_observation(analysis, signal_rows[-1] if signal_rows else None, interval),
        }
        # Retain the latest confirmation for inspection; entry validity and
        # its two-session deadline are checked separately below.
        if interval == "1d" and analysis.get("signal_history"):
            item.update(analysis["signal_history"][-1])
        elif interval != "1d":
            # Keep only the latest actually observed confirmed event. Window
            # reconstruction never supplies an old "new" event or a new id.
            item.update(signal="wait",pattern="none")
            for field in ("stop_price","reference_price","confirmed_date","signal_id"):
                item.pop(field,None)
            events = snapshot.get("analysis",{}).get("signals",[])
            if events:
                item.update(events[-1])
            entry_key=code+":"+interval+":"+mode
            recent_entry=self.host.store.strategy_config().get("local_minute_recent_entries",{}).get(entry_key)
            if recent_entry and item.get("signal")=="wait":
                stamp=observation_timestamp(recent_entry.get("confirmed_date"))
                if stamp is not None and stamp.date()==now.date() and len(execution_bars_after(rows,code,recent_entry["confirmed_date"],now))<2:
                    item.update(recent_entry)
            intent = self.host.store.strategy_config().get("local_minute_exit_intents",{}).get(code+":"+interval)
            if intent:
                live = {lot.get("lot_id") for lot in self.host.store.data.get("lots",[]) if int(lot.get("qty") or 0)>0}
                if any(target in live for target in intent.get("target_lot_ids",[])):
                    item.update(intent)
        item["signal_origin_date"] = item.get("candidate_confirmed_date") or item.get("confirmed_date")
        item.update(code=code, name=quote.name if quote else code, bars=len(rows) if interval=="1d" else snapshot.get("bars",0),
                    last_bar=(rows[-1]["date"] if rows else "") if interval=="1d" else snapshot.get("last_bar",""), interval=interval, quantity=0,
                    stage="等待结构", eligible=False, blocks=[], data_warnings=data_warnings)
        if not is_tradable_security(code):
            item.update(stage="指数仅观察", reason="指数用于市场参考，不能提交买卖")
            return item
        local_lots = [lot for lot in host.store.data.get("lots", [])
                      if lot.get("code") == code and int(lot.get("qty") or 0) > 0 and lot.get("local_signal_id")]
        if local_lots:
            host.store.ensure_lot_ids()
        applied = (host.store.data.get("corporate_actions_applied") or {}).get(code,[])
        distribution_wait = any(pending_lot_distributions(lot,code,now.date().isoformat(),applied) for lot in local_lots)
        # Each purchase retains its own invalidation price. Armed T+1 batches
        # remain armed, but must not cause unrelated additions to be liquidated.
        triggered_lots = [] if distribution_wait else [lot for lot in local_lots if lot.get("stop_triggered") or
                          (quote and float(lot.get("structure_stop") or 0) > 0 and
                           quote.price <= float(lot["structure_stop"]))]
        if triggered_lots:
            targets = [lot["lot_id"] for lot in triggered_lots]
            item.update(signal="sell", pattern="结构失效退出",
                        stop_price=max(float(lot.get("structure_stop") or 0) for lot in triggered_lots),
                        target_lot_ids=targets, signal_id="stop:" + ":".join(targets),
                        confirmed_date=now.date().isoformat(), reason="仅退出已触发各自结构失效位的买入批次")
        elif item.get("signal") == "sell" and not local_lots:
            item.update(stage="卖点仅观察", reason="该股票没有本地策略持仓，保留卖点供参考")
            return item
        if item.get("signal") not in ("buy", "sell"):
            recent = next((order for order in reversed(host.store.data.get("pending_orders", []))
                           if order.get("code") == code and order.get("local_signal_id")), None)
            if recent:
                item["stage"] = {"ACTIVE": "已有委托等待成交", "FILLED": "已有成交 / 等待新结构",
                                 "FAILED": "原委托失败", "EXPIRED": "原委托已到期", "CANCELLED": "原委托已撤销"}.get(recent.get("status"), "等待新结构")
                item["reason"] = str(item.get("reason") or "") + "；最近委托：" + str(recent.get("wait_reason") or recent.get("error") or recent.get("reason") or "")
            if data_warnings:
                item["reason"] = "；".join(data_warnings + [str(item.get("reason", ""))])
            if len(rows) < 60:
                item["reason"] = f"仅{item['bars']}根{interval} K；" + str(item.get("reason", ""))
            if distribution_wait:
                item.update(stage="除权持仓待核验",reason="除权持仓/保护价待核验；研究价格校正不代替实际账户权益校正")
            return item
        signal_id = code + ":" + (interval+":" if interval != "1d" else "") + str(item.get("signal_id") or "")
        item["local_signal_id"] = signal_id
        blocks = item["blocks"]
        if distribution_wait:
            blocks.append("除权持仓/保护价待核验；研究价格校正不代替实际账户权益校正")
        if not host.store.is_strategy_enabled("chan_daily"):
            blocks.append("本地缠论策略已在设置中停用")
        if not quote:
            blocks.append("无实时报价，先刷新行情")
        else:
            if quote.code != code:
                blocks.append("报价证券代码不匹配，等待正确行情")
            stale = quote_freshness_error(quote, now)
            if stale:
                blocks.append(stale)
        action = item["signal"]
        if item.get("pattern") != "结构失效退出":
            confirmation = str(item.get("confirmed_date") or "")
            if not confirmation:
                blocks.append("结构尚未给出确认日期")
            elif interval != "1d":
                confirmed_stamp = observation_timestamp(confirmation)
                quote_stamp = observation_timestamp(str(getattr(quote,"asof_date","") or "")+" "+str(getattr(quote,"time_label","") or "")) if quote else None
                if confirmed_stamp is None or confirmed_stamp >= now or (quote_stamp is not None and quote_stamp <= confirmed_stamp):
                    blocks.append("等待已完成确认K之后的新报价，不能使用未来或确认前信号")
                if action=="buy" and confirmed_stamp is not None:
                    elapsed = execution_bars_after(rows,code,confirmation,now)
                    if len(elapsed)>=2:
                        blocks.append("买点确认后两个正量5分钟K已结束，等待新确认")
            elif confirmation > now.date().isoformat():
                blocks.append("结构确认日在未来，不能使用未来信号")
            elif confirmation == now.date().isoformat():
                blocks.append("等待确认后的下一交易日，不能在确认日成交")
        if action == "buy":
            protection_error = buy_protection_error(item, quote, rows)
            if protection_error:
                blocks.append(protection_error)
            cancelled_setup = any(order.get("local_signal_id") == signal_id and order.get("status") == "CANCELLED"
                                  and order.get("cancel_reason") in ("buy_setup_invalidated", "buy_setup_invalidated_history")
                                  for order in host.store.data.get("pending_orders", []))
            if cancelled_setup:
                blocks.append("该买点已因保护价失效撤销，原信号不能重新入场")
            if interval != "1d":
                item.update(local_buy_ttl_bars=2,local_execution_interval="5m")
                from minute_history import CN_ENDS,HK_5_ENDS
                ends = HK_5_ENDS if code.startswith("hk") else CN_ENDS["5m"]
                expected = sorted(now.date().isoformat()+" "+e for e in ends if observation_timestamp(now.date().isoformat()+" "+e) <= now)
                if not rows or (expected and rows[-1]["date"] < expected[-1]):
                    blocks.append("最新5分钟执行观测尚未到达；延迟历史不能证明当前买点仍在有效窗口")
            else:
                try:
                    expires = local_buy_expiry(str(item.get("confirmed_date") or ""), code, calendar)
                    item.update(local_expires_at=expires.isoformat(timespec="seconds"), local_buy_ttl_sessions=2)
                    if now >= expires:
                        blocks.append(f"买点两交易日有效期已结束（{expires:%Y-%m-%d %H:%M}），等待新确认")
                except (ValueError, TypeError):
                    blocks.append("确认日期或交易日历无效，无法确定买单有效期")
            try:
                price = float(item.get("reference_price") or 0)
                if not math.isfinite(price) or price <= 0:
                    raise ValueError("invalid confirmation close")
                item["limit_price"] = price
            except (TypeError, ValueError):
                price = None
                blocks.append("缺少有效的最终确认收盘价，不能确定固定买入限价")
            if quote and price is not None:
                minimum, step, _ = host.store.order_rule(code)
                item["quantity"] = order_quantity(host.store.strategy_config(), code, minimum)
                if item["quantity"] < minimum or item["quantity"] % step:
                    blocks.append(f"买入数量须至少{minimum}股，并按{step}股递增，请修改每笔股数")
                if item["quantity"] * item["limit_price"] > host.store.available_cash() + 1e-8:
                    blocks.append("可用资金不足填写的股数，请调整股数或释放冻结资金")
        else:
            item["quantity"] = host.store.available_sell_qty(code, local_only=True,
                                                            lot_ids=item.get("target_lot_ids"))
            if item["quantity"] <= 0:
                blocks.append("本地持仓暂无可卖数量（A股T+1或已冻结）")
            if quote:
                item["limit_price"] = round(float(quote.price), 3 if code.startswith("hk") else 2)
        time_error = trading_time_error(code, now)
        if time_error:
            blocks.append(time_error)
        if quote and item["quantity"]:
            blocks.extend(host.risk_violations_for_order(action, quote, item["quantity"], item["limit_price"]))
        item["eligible"] = not blocks
        item["stage"] = "待提交模拟委托" if not blocks else "已确认 / 执行受限"
        if not blocks:
            item["reason"] = str(item.get("reason") or "") + ("；可按填写股数提交，允许加仓和手工重投" if action == "buy" else "；仅卖出本地策略来源的可卖持仓")
            if action == "buy":
                item["reason"] += (f"；限价固定为确认收盘价 {item['limit_price']:.3f}，有效至 {item['local_expires_at']}" if interval=="1d" else
                                   f"；限价固定为确认收盘价 {item['limit_price']:.3f}，下单后两个正量已完成5分钟K未成交则到期")
        if blocks:
            item["reason"] = "；".join(dict.fromkeys(blocks))
        return item

    def refresh_rows(self):
        previous = self.table.currentRow()
        selected = self.rows[previous]["code"] if 0 <= previous < len(self.rows) else ""
        self._refreshing = True
        calendar = self._calendar()
        now = dt.datetime.now()
        self.rows = [self._candidate(code, now, calendar) for code in self.host.strategy_code_universe()]
        self.table.setRowCount(len(self.rows))
        for i, row in enumerate(self.rows):
            overview = structure_overview(row)
            center = overview["center"]
            confirmed = overview["confirmed"]
            invalidation = overview["invalidation"]
            center_text = (f"{center['low']:.3f}–{center['high']:.3f}\n{center['location'] or '位置待核验'}"
                           if center else "待形成")
            when = confirmed["confirmed_at"] if confirmed else "—"
            if confirmed and not confirmed["on_latest_bar"]:
                when = "上次 " + when
            period = "日线" if row["interval"] == "1d" else row["interval"].replace("m", "分钟")
            values = [row["code"] + "\n" + row["name"], period + "\n笔结构代理", center_text,
                      overview["state_label"], when, f"{invalidation['price']:.3f}" if invalidation else "—",
                      str(row["quantity"] or "—"), row["stage"], str(row.get("reason") or "")]
            tips = {
                1: f"{overview['model']}\n{row['bars']} 根已完成 K 线\n末根 {row['last_bar'] or '—'}",
                2: f"{center_text}\n{center['state_label']}\n形成于 {center['formed_at']}\n{center['price_basis']}"
                   if center else str(overview["analysis_reason"] or ""),
                3: overview["observation"] and overview["observation"].get("reason") or values[3],
            }
            if invalidation:
                tips[5] = f"{invalidation['applies_to']} · {invalidation['price_basis']}\n触及或跌破 {invalidation['price']:.3f}"
            for j, value in enumerate(values):
                cell = QTableWidgetItem(value)
                cell.setToolTip(tips.get(j, value))
                cell.setTextAlignment(Qt.AlignLeft | Qt.AlignVCenter)
                self.table.setItem(i, j, cell)
        if selected:
            selected_index = next((i for i, row in enumerate(self.rows) if row["code"] == selected), -1)
            if selected_index >= 0:
                self.table.selectRow(selected_index)
        self._refreshing = False
        ready = sum(bool(r["eligible"]) for r in self.rows)
        state = "自动提交模拟委托已开启（仅运行软件且行情有效时工作）" if self.automatic.isChecked() else "自动提交已关闭；买卖点及结构止损均只提示，需选中后提交"
        period_policy = ("实时日线买单固定确认收盘价，有效至后两个市场交易日的收盘后5分钟；本地卖单跨一交易日仍未成交时重新报价。" if selected_interval(self)=="1d" else
                         "分钟买单固定确认价，下单后两个正量已完成5分钟K未成交到期；卖单每个正量5分钟K后按新报价重新定价。延迟历史不足以验证买点窗口时等待刷新。")
        self.state.setText(f"{state}。当前可提交 {ready} 条。同股活动委托上限3；买点保护价失效后不再入场。"
                           "有效信号可手工重投、已有持仓可加买；自动模式每个新确认事件只派发一次。"
                           + period_policy + " 退出意图跨T+1保留；研究参数独立。")
        self.show_selected_detail()

    def show_selected_detail(self):
        if self._refreshing:
            return
        index = self.table.currentRow()
        if 0 <= index < len(self.rows):
            row = self.rows[index]
            evidence = row.get("evidence") or row.get("context")
            evidence_text = "\n结构依据：" + describe_evidence(evidence,row.get("interval","1d")) if evidence else ""
            structure = row.get("structure_summary", {})
            structure_text = (f"\n结构进度：分型 {structure.get('fractals', 0)}，笔 {structure.get('strokes', 0)}，笔中枢 {structure.get('centers', 0)}，"
                              f"已确认线段诊断 {structure.get('segments', 0)}。当前默认笔中枢代理，尚未递归联立；时间周期不等于递归级别；"
                              f"未完成线段：{structure.get('pending', '待形成')}")
            self.detail.setText(f"{row['code']} {row['name']} · {row['stage']}：{row.get('reason') or ''}" + evidence_text + structure_text)
            if row.get("signal") == "buy":
                protection_label = {"first_buy_candidate_low": "一买原候选极值低点",
                                    "candidate_retest_low": "二 / 三买原回试低点"}.get(row.get("protection_kind"), "买点结构低点")
                self.detail.setText(self.detail.text() + f"\n买点保护价类型：{protection_label}；候选起点 {row.get('signal_origin_date') or '—'}，"
                                    f"最终确认 {row.get('confirmed_date') or '—'}。")
            minimum, step, _ = self.host.store.order_rule(row["code"])
            self.quantity_input.blockSignals(True)
            self.quantity_input.setSingleStep(step)
            self.quantity_input.setValue(order_quantity(self.host.store.strategy_config(), row["code"], minimum))
            self.quantity_input.setEnabled(row["stage"] != "指数仅观察")
            self.quantity_input.blockSignals(False)
            self.quantity_label.setText(f"{row['code']} {row['name']} 每笔买入股数：")
        else:
            self.detail.setText("选择股票查看完整的结构与执行说明。")
            self.quantity_input.setEnabled(False)

    def context(self, *, refresh=True):
        if refresh:
            self.refresh_rows()
        return {"model": "chan_daily_stroke_proxy_v2" if selected_interval(self)=="1d" else "chan_minute_stroke_proxy_v2", "mode": self.mode.currentData(),
                "interval":selected_interval(self),"execution_interval":"1d" if selected_interval(self)=="1d" else "5m",
                "confirmation": "retest", "entry_policy": "validated",
                **({"local_buy_ttl_sessions":2,"local_exit_reprice_sessions":1} if selected_interval(self)=="1d" else
                   {"local_buy_ttl_bars":2,"local_exit_reprice_bars":1}),
                "auto_submit": self.automatic.isChecked(), "candidates": self.rows,
                "overview": [structure_overview(row) for row in self.rows],
                "order_quantities": self.host.store.strategy_config().get("local_order_quantities", {}),
                "scope": "选定周期的笔结构近似，不是完整递归缠论；CAN SLIM评分不作为结构买点的必要条件"}

    def _submit(self, row, *, automatic=False):
        if not row.get("eligible"):
            return False
        metadata = dict(local_signal_id=row["local_signal_id"], structure_stop=row.get("stop_price"),
                        signal_confirmed_at=row.get("confirmed_date"), local_model="chan_daily_stroke_proxy_v2" if selected_interval(self)=="1d" else "chan_minute_stroke_proxy_v2",
                        local_interval=row.get("interval") or selected_interval(self),
                        local_entry_policy="validated",
                        protection_scope=row.get("protection_kind") or ("first_buy_candidate_low" if row.get("kind") == "first_buy" else "candidate_retest_low"),
                        signal_origin_date=row.get("signal_origin_date") or row.get("candidate_confirmed_date") or row.get("confirmed_date"),
                        local_submission_kind="automatic" if automatic else "manual")
        if row["signal"] == "buy":
            if selected_interval(self)=="1d":
                metadata.update(local_expires_at=row.get("local_expires_at"), local_buy_ttl_sessions=2)
            else:
                metadata.update(local_execution_interval="5m",local_buy_ttl_bars=2)
        else:
            if selected_interval(self)=="1d":
                metadata["local_exit_reprice_sessions"] = 1
            else:
                metadata.update(local_execution_interval="5m",local_exit_reprice_bars=1)
        if row.get("target_lot_ids"):
            metadata["target_lot_ids"] = list(row["target_lot_ids"])
        if automatic:
            metadata["local_auto_event_id"] = automatic_event_id(self,row)
        self.host.store.add_pending_order(row["signal"], self.host.quote_cache[row["code"]],
            row["quantity"], row["limit_price"], "本地策略", str(row.get("pattern") or "") + "；" + str(row.get("reason") or ""),
            metadata=metadata)
        return True

    def submit_selected(self):
        index = self.table.currentRow()
        code = self.rows[index]["code"] if 0 <= index < len(self.rows) else ""
        self.refresh_rows()
        row = next((item for item in self.rows if item["code"] == code), None)
        if not row:
            self.host.status.setText("请先选中一只股票。")
            return
        if not row["eligible"]:
            self.host.status.setText(row["stage"] + "：" + str(row.get("reason") or ""))
            return
        try:
            self._submit(row)
            self.host.try_execute_pending_orders()
            self.host.render_all()
            self.refresh_rows()
        except ValueError as exc:
            self.host.status.setText(f"本地候选未提交：{exc}")

    def on_quotes_refreshed(self):
        if getattr(self.host, "_closing", False):
            return
        from StockTradingSim import trading_time_error
        # A stop hit while CN shares are T+1-locked remains an exit instruction,
        # even if the quote recovers before those shares become sellable.
        changed = False
        now = dt.datetime.now()
        for lot in self.host.store.data.get("lots", []):
            code = str(lot.get("code") or "")
            quote = self.host.quote_cache.get(code)
            stop = float(lot.get("structure_stop") or 0)
            applied = (self.host.store.data.get("corporate_actions_applied") or {}).get(code,[])
            if pending_lot_distributions(lot,code,now.date().isoformat(),applied):
                continue
            if (lot.get("local_signal_id") and not lot.get("stop_triggered") and quote and stop > 0
                    and quote.price <= stop and not quote_freshness_error(quote, now)
                    and not trading_time_error(code, now)):
                lot["stop_triggered"] = True
                lot["stop_trigger_evidence"]={"kind":"fresh_quote","observed_at":now.isoformat(timespec="seconds"),"price":float(quote.price),"protection_price":stop}
                changed = True
            if lot.get("local_signal_id") and not lot.get("stop_triggered"):
                evidence = intraday_stop_observation(lot,code,getattr(self.host,"intraday_cache",{}).get(code,[]),now,applied)
                if evidence:
                    lot.update(stop_triggered=True,stop_trigger_evidence=evidence)
                    changed = True
        if changed:
            self.host.store.save()
        self.refresh_rows()
        if selected_interval(self)!="1d" and hasattr(self,"request_minute_refresh"):
            self.request_minute_refresh()
        if not self.automatic.isChecked() or not self.host.strategy_enabled("chan_daily"):
            return
        for code in [row["code"] for row in self.rows if row["eligible"]]:
            # Re-evaluate cash/reservations after every submission.
            row = self._candidate(code, dt.datetime.now(), self._calendar())
            # Transport idempotency applies only to automatic dispatch. It is not
            # an eligibility check: the same signal remains manually repeatable.
            dispatches = self.host.store.strategy_config().setdefault("local_auto_dispatches", {})
            dispatch_key = self.mode.currentData() + ":" + (selected_interval(self)+":" if selected_interval(self)!="1d" else "") + code
            signal_key = row.get("local_signal_id")
            event_key = automatic_event_id(self,row)
            handled = self.host.store.strategy_config().setdefault("local_auto_events", {})
            # The order itself is persisted atomically with this identity; an
            # interruption before saving the extra index must not duplicate it.
            recorded = any(o.get("local_auto_event_id") == event_key
                           for o in self.host.store.data.get("pending_orders", []))
            if handled.get(event_key) or recorded or dispatches.get(dispatch_key) == signal_key:
                continue
            try:
                if self._submit(row, automatic=True):
                    handled[event_key] = dt.datetime.now().isoformat(timespec="seconds")
                    self.host.store.save()
                    self.host.try_execute_pending_orders()
            except ValueError as exc:
                self.host.status.setText(f"{code} 本地候选未提交：{exc}")
        self.refresh_rows()

    def on_intraday_refreshed(self):
        # Date-proven raw minute lows may reveal a hit between quote refreshes.
        # This arms the same persistent exit; matching still uses fresh quotes.
        self.on_quotes_refreshed()

    def request_minute_refresh(self, force=False):
        interval=selected_interval(self)
        if interval=="1d" or getattr(self.host,"_closing",False):
            return
        if self.signal_worker is not None and self.signal_worker.isRunning():
            return
        now=dt.datetime.now()
        key=(interval,self.mode.currentData(),now.strftime("%Y-%m-%d %H"),now.minute//5)
        if not force and self._last_minute_request==key:
            return
        from minute_signal_worker import MinuteSignalWorker
        codes=[code for code in self.host.strategy_code_universe() if not code.startswith(("sh000","sz399"))]
        if self.signal_worker is not None:
            self.signal_worker.deleteLater()
        self.signal_worker=MinuteSignalWorker(codes,interval,self.mode.currentData(),now,parent=self)
        self._last_minute_request=key
        self.signal_worker.progress.connect(self.state.setText)
        self.signal_worker.completed.connect(self._minute_done)
        self.signal_worker.finished.connect(self._minute_finished)
        self.signal_worker.start()

    def _minute_finished(self):
        if self._last_minute_request is None and selected_interval(self)!="1d" and not getattr(self.host,"_closing",False):
            self.request_minute_refresh(force=True)

    def _minute_done(self,result):
        if getattr(self.host,"_closing",False) or result.get("interrupted"):
            return
        if result.get("interval")!=selected_interval(self) or result.get("mode")!=self.mode.currentData():
            self._last_minute_request=None
            return
        self._minute_snapshots=result.get("results",{})
        if not hasattr(self.host,"live_minute_execution_rows"):
            self.host.live_minute_execution_rows={}
        changed=False;now=dt.datetime.now();cfg=self.host.store.strategy_config()
        seen=cfg.setdefault("local_minute_last_observed",{})
        intents=cfg.setdefault("local_minute_exit_intents",{})
        entries=cfg.setdefault("local_minute_recent_entries",{})
        for code,snapshot in self._minute_snapshots.items():
            self.host.live_minute_execution_rows[code]=snapshot["raw_execution_rows"]
            key=code+":"+selected_interval(self)
            previous=seen.get(key,"");latest=snapshot.get("last_bar","")
            if latest>previous:
                seen[key]=latest;changed=True
                for event in snapshot.get("analysis",{}).get("signals",[]):
                    stamp=observation_timestamp(event.get("confirmed_date"))
                    if stamp is None or stamp.date()!=now.date():
                        continue
                    if event.get("signal")=="buy":
                        entries[key+":"+self.mode.currentData()]=dict(event);changed=True
                        continue
                    if event.get("signal")!="sell":
                        continue
                    self.host.store.ensure_lot_ids()
                    targets=[lot["lot_id"] for lot in self.host.store.data.get("lots",[]) if lot.get("code")==code and lot.get("local_signal_id") and int(lot.get("qty") or 0)>0]
                    if targets:
                        intents[key]={**event,"target_lot_ids":targets};changed=True
        for code,error in result.get("errors",{}).items():
            self._minute_snapshots[code]={"interval":selected_interval(self),"mode":self.mode.currentData(),"analysis":{"signal":"wait","status":"data_error","reason":"分钟历史获取失败："+error},"warnings":[error]}
            self.host.live_minute_execution_rows.pop(code,None)
        if changed:
            self.host.store.save()
        self.host.try_execute_pending_orders()
        self.on_quotes_refreshed()

    def _save_backtest_settings(self):
        previous = self.host.store.data.get("backtest_settings")
        saved = dict(previous) if isinstance(previous, dict) else {}
        saved.update(self.backtest_settings.settings())
        self.host.store.data["backtest_settings"] = saved
        self.host.store.save()
        self._update_backtest_labels()

    def _update_backtest_labels(self):
        period = self.backtest_settings.period
        source = "本地缓存" if period.currentData() == "1d" else "获取历史"
        self.run_button.setText(f"开始{period.currentText()}回测（{source}）")

    def start_backtest(self):
        from StockTradingSim import runtime_dir
        if self.worker and self.worker.isRunning():
            return
        if getattr(self.host, "_closing", False):
            return
        try:
            settings = self.backtest_settings.settings()
            codes = [code for code in self.host.strategy_code_universe() if not code.startswith(("sh000", "sz399"))]
            if settings["interval"] == "1d":
                calendar = self._calendar()
                # Cut the requested endpoint before validation: a later invalid
                # bar must not shorten an earlier experiment's usable history.
                dataset = {code: completed_bars([row for row in self.host.daily_kline_dicts(code)
                                                if str(row.get("date", "")) <= settings["end"]],
                                               code, dt.datetime.now(), calendar)[0] for code in codes}
            else:
                # Minutes are fetched only by the research worker, even when
                # there is no daily cache for these symbols.
                dataset = {code: [] for code in codes}
            quantities = {code: order_quantity(self.host.store.strategy_config(), code, self.host.store.order_rule(code)[0])
                          for code in dataset}
            lot_rules = {code: self.host.store.order_rule(code)[:2] for code in dataset}
            worker = BacktestWorker(dataset, "first_second_third", Path(runtime_dir()) / "reports" / "backtest", self,
                                    order_quantities=quantities, lot_rules=lot_rules, **settings)
        except (ValueError, TypeError, KeyError) as exc:
            self.backtest_hint.setText("无法开始回测：" + str(exc))
            return
        if self.worker is not None:
            self.worker.deleteLater()
        self.worker = worker
        self._save_backtest_settings()
        self.worker.progress.connect(self.backtest_hint.setText)
        self.worker.completed.connect(self._backtest_done)
        self.worker.finished.connect(self._backtest_finished)
        self.run_button.setEnabled(False)
        self.cancel_button.setEnabled(True)
        self.backtest_settings.setEnabled(False)
        self.backtest_hint.setText("正在准备本地日 K 快照…" if settings["interval"] == "1d" else
                                  "正在后台获取公开分钟历史；可用时段取决于数据源，本次只运行独立研究账本。")
        self.worker.start()

    def cancel_backtest(self):
        if self.worker and self.worker.isRunning():
            self.worker.requestInterruption()
            self.cancel_button.setEnabled(False)
            self.backtest_hint.setText("正在取消；当前网络请求或 K 线计算返回后停止，已完成结果仍可查阅。")

    def _backtest_finished(self):
        self.run_button.setEnabled(True)
        self.cancel_button.setEnabled(False)
        self.backtest_settings.setEnabled(True)

    def _backtest_done(self, path, error):
        if path:
            self.host.store.data.setdefault("backtest_settings", {})["last_report"] = path
            self.host.store.save()
        if error:
            self.backtest_hint.setText(error + ("。本次报告：" + path if path else ""))
        else:
            self.backtest_hint.setText("回测已完成：" + path + "。当前账户未产生任何回测委托。")

    def open_backtest(self):
        from StockTradingSim import runtime_dir
        saved = self.host.store.data.get("backtest_settings")
        path = saved.get("last_report") if isinstance(saved, dict) else None
        if not path:
            path = self.host.store.strategy_config().get("last_backtest_report")
        if not path:
            path = str(Path(runtime_dir()) / "reports" / "strategy-review.html")
        if os.path.isfile(path):
            os.startfile(path)
        else:
            self.backtest_hint.setText("暂无回测报告，请选择周期和日期并运行回测。")
