"""Qt worker adapter; all computation/output happens outside the GUI thread."""
from __future__ import annotations

from copy import deepcopy
from bisect import bisect_right
from dataclasses import asdict, is_dataclass
from datetime import date, datetime, timedelta, timezone
import json
import math
from pathlib import Path
from uuid import uuid4

import requests
from PySide6.QtCore import QDate, QThread, Signal
from PySide6.QtWidgets import (QCheckBox, QComboBox, QDateEdit, QDoubleSpinBox, QGroupBox,
                              QHBoxLayout, QLabel, QVBoxLayout)

from chan_strategy import analyze_chan
from chan_recursive import analyze_recursive_chan
from chan_research import build_chan_research
from scripts.fetch_backtest_data import validate
from scripts.run_strategy_backtest import render_report, COMPLETION_LABELS
from scripts.monthly_performance import attach_performance_period
from strategy_backtest import run_backtest
from corporate_action_catalog import NAMES, actions_for_data
from corporate_actions import prepare_prices
from minute_signal_worker import aggregate_signal_bars


MODE_LABELS = {"third_buy": "仅三买", "second_third": "二买 + 三买",
               "first_second_third": "一买 + 二买 + 三买"}
INTERVAL_LABELS = {"1d": "日线", "5m": "5 分钟", "30m": "30 分钟", "60m": "60 分钟"}
_UNSET = object()


def validate_minute_rows(rows, before, asof, interval):
    """Validate a bounded snapshot without splicing across bad historic prices."""
    by_time, invalid, excluded, duplicates = {}, [], [], []
    for source in rows:
        row = dict(source)
        if row.get("interval") not in (None, interval):
            raise ValueError("分钟输入周期与执行周期不一致，不能把粗周期K线当作5分钟撮合")
        stamp = str(row.get("date", ""))
        moment = datetime.strptime(stamp, "%Y-%m-%d %H:%M")
        if moment.strftime("%Y-%m-%d %H:%M") != stamp:
            raise ValueError("分钟 K 时间必须完整使用 YYYY-MM-DD HH:MM")
        if moment.date() >= before or moment > asof.replace(tzinfo=None):
            excluded.append(stamp)
            continue
        try:
            for name in ("open", "high", "low", "close", "volume"):
                if isinstance(row[name], bool):
                    raise ValueError("行情数值不能是布尔值")
                row[name] = float(row[name])
                if not math.isfinite(row[name]) or row[name] < 0 or (name in ("open", "high", "low", "close") and row[name] == 0):
                    raise ValueError("价格必须有限且为正，成交量必须有限且非负")
            # Yahoo provides OHLCV without turnover. Keep missing turnover
            # explicitly null; it is not zero and is not price × volume.
            amount = row.get("amount")
            if amount is None:
                row["amount"] = None
            else:
                if isinstance(amount, bool):
                    raise ValueError("成交额不能是布尔值")
                row["amount"] = float(amount)
                if not math.isfinite(row["amount"]) or row["amount"] < 0:
                    raise ValueError("有提供成交额时必须有限且非负")
            if not row["low"] <= min(row["open"], row["close"]) <= max(row["open"], row["close"]) <= row["high"]:
                raise ValueError("OHLC 高低区间不一致")
        except (KeyError, TypeError, ValueError, OverflowError) as exc:
            invalid.append({"date": stamp, "reason": str(exc)})
            continue
        if stamp in by_time:
            identical = by_time[stamp] == row
            duplicates.append({"date": stamp, "identical": identical})
            if not identical:
                raise ValueError(f"同一时刻存在冲突分钟 K：{stamp}")
        by_time[stamp] = row
    last_invalid = max((item["date"] for item in invalid), default=None)
    bars = [by_time[key] for key in sorted(by_time) if not last_invalid or key > last_invalid]
    return bars, {"interval": interval, "raw_rows": len(rows), "valid_rows": len(bars),
                  "invalid_rows": invalid, "last_invalid_date": last_invalid, "duplicate_dates": duplicates,
                  "excluded_incomplete_or_future_dates": excluded,
                  "short_history_under_250_bars": len(bars) < 250,
                  "invalid_history_policy": "仅保留最后无效 K 线后的连续有效片段，不拼接异常前后走势。"}


class BacktestSettingsWidget(QGroupBox):
    """Research-only controls; callers persist them outside live strategy settings."""
    settings_changed = Signal()

    def __init__(self, settings=None, parent=None):
        super().__init__("独立回测研究参数", parent)
        saved = settings if isinstance(settings, dict) else {}
        layout = QVBoxLayout(self)
        interval_row = QHBoxLayout()
        interval_row.addWidget(QLabel("信号周期"))
        self.period = QComboBox()
        for value, title in INTERVAL_LABELS.items():
            self.period.addItem(title, value)
        self.period.setCurrentIndex(max(0, self.period.findData(saved.get("interval", "1d"))))
        interval_row.addWidget(self.period)
        self.data_note = QLabel()
        self.data_note.setWordWrap(True)
        interval_row.addWidget(self.data_note, 1)
        layout.addLayout(interval_row)
        model_row = QHBoxLayout()
        model_row.addWidget(QLabel("结构模型"))
        self.model = QComboBox()
        self.model.addItem("笔结构代理（对照基线）", "stroke_proxy")
        self.model.addItem("递归完成走势（保守研究子集）", "recursive_completed_subset")
        self.model.setCurrentIndex(max(0, self.model.findData(saved.get("model", "stroke_proxy"))))
        model_row.addWidget(self.model)
        model_row.addWidget(QLabel("递归分解"))
        self.completion_policy = QComboBox()
        for value, title in COMPLETION_LABELS.items():
            self.completion_policy.addItem(title, value)
        # Saved recursive experiments retain the previous partition.
        initial_policy = saved.get("completion_policy", "preserve_trend" if
                                   saved.get("model") == "recursive_completed_subset" else "first_completed_return")
        self.completion_policy.setCurrentIndex(max(0, self.completion_policy.findData(initial_policy)))
        model_row.addWidget(self.completion_policy)
        model_row.addStretch(1)
        layout.addLayout(model_row)
        policy_row = QHBoxLayout()
        policy_row.addWidget(QLabel("代理买点确认"))
        self.confirmation = QComboBox()
        self.confirmation.addItem("回试确认（修正版）", "retest")
        self.confirmation.addItem("旧版确认（对照）", "legacy")
        self.confirmation.setCurrentIndex(max(0, self.confirmation.findData(saved.get("confirmation", "retest"))))
        policy_row.addWidget(self.confirmation)
        policy_row.addWidget(QLabel("买入委托"))
        self.entry_policy = QComboBox()
        self.entry_policy.addItem("检查买点保护价", "validated")
        self.entry_policy.addItem("旧版入场（对照）", "legacy")
        corrected = self.confirmation.currentData() == "retest"
        self.entry_policy.setCurrentIndex(max(0, self.entry_policy.findData(saved.get("entry_policy", "validated" if corrected else "legacy"))))
        policy_row.addWidget(self.entry_policy)
        policy_row.addStretch(1)
        layout.addLayout(policy_row)
        order_row = QHBoxLayout()
        order_row.addWidget(QLabel("买单有效 K 数"))
        self.buy_ttl = QComboBox()
        self.exit_reprice = QComboBox()
        for value in (1, 2, 3, None):
            self.buy_ttl.addItem(str(value) if value else "不超时", value)
            self.exit_reprice.addItem(f"等待 {value} 根后重新报价" if value else "保持原限价（旧版）", value)
        self.buy_ttl.setCurrentIndex(max(0, self.buy_ttl.findData(saved.get("buy_order_ttl_bars", 2 if corrected else None))))
        self.exit_reprice.setCurrentIndex(max(0, self.exit_reprice.findData(saved.get("exit_reprice_bars", 1 if corrected else None))))
        order_row.addWidget(self.buy_ttl)
        order_row.addWidget(QLabel("卖出持续退出"))
        order_row.addWidget(self.exit_reprice)
        order_row.addStretch(1)
        layout.addLayout(order_row)
        dates = QHBoxLayout()
        self.start_date = QDateEdit()
        self.end_date = QDateEdit()
        for widget, key, default in ((self.start_date, "start", "2024-10-01"),
                                     (self.end_date, "end", QDate.currentDate().toString("yyyy-MM-dd"))):
            value = QDate.fromString(str(saved.get(key) or default), "yyyy-MM-dd")
            widget.setCalendarPopup(True)
            widget.setDisplayFormat("yyyy-MM-dd")
            widget.setDate(value if value.isValid() else QDate.fromString(default, "yyyy-MM-dd"))
        dates.addWidget(QLabel("开始"))
        dates.addWidget(self.start_date)
        dates.addWidget(QLabel("结束（含当日）"))
        dates.addWidget(self.end_date)
        dates.addWidget(QLabel("每股独立初始资金"))
        self.initial_cash = QDoubleSpinBox()
        self.initial_cash.setRange(0.01, 1_000_000_000_000)
        self.initial_cash.setDecimals(2)
        self.initial_cash.setSingleStep(10000)
        try:
            cash = float(saved.get("initial_cash", 500000))
        except (TypeError, ValueError):
            cash = 500000
        self.initial_cash.setValue(cash if math.isfinite(cash) and cash > 0 else 500000)
        dates.addWidget(self.initial_cash)
        dates.addStretch(1)
        layout.addLayout(dates)
        choices = QHBoxLayout()
        choices.addWidget(QLabel("对比模式"))
        self.mode_checks = {}
        selected_modes = saved.get("modes", ["first_second_third"])
        if not isinstance(selected_modes, list):
            selected_modes = ["first_second_third"]
        for mode, title in MODE_LABELS.items():
            checkbox = QCheckBox(title)
            checkbox.setChecked(mode in selected_modes)
            self.mode_checks[mode] = checkbox
            choices.addWidget(checkbox)
        choices.addSpacing(16)
        choices.addWidget(QLabel("单边成本"))
        self.cost_checks = {}
        selected_costs = saved.get("costs_bps", [15, 30])
        if not isinstance(selected_costs, list):
            selected_costs = [15, 30]
        for cost in (15, 30):
            checkbox = QCheckBox(f"{cost} bp")
            checkbox.setChecked(cost in selected_costs)
            self.cost_checks[cost] = checkbox
            choices.addWidget(checkbox)
        choices.addStretch(1)
        layout.addLayout(choices)
        note = QLabel("仅分析已收盘 K 线；起始日前历史用于结构预热。1 bp = 0.01%，成本按买卖各计一次。"
                      "切换确认规则会载入对应委托预设，可继续调整。卖出重新报价保留退出意图。"
                      "递归研究使用完整下级回试，基础线段可能长期待定；不声称完整唯一分解。"
                      "这些参数仅用于研究，不改变盯盘策略、自动状态或每笔股数。")
        note.setWordWrap(True)
        layout.addWidget(note)
        self.start_date.dateChanged.connect(self.settings_changed)
        self.end_date.dateChanged.connect(self.settings_changed)
        self.initial_cash.valueChanged.connect(self.settings_changed)
        self.period.currentIndexChanged.connect(self._update_source_note)
        self.period.currentIndexChanged.connect(self.settings_changed)
        self.confirmation.currentIndexChanged.connect(self._load_confirmation_preset)
        self.model.currentIndexChanged.connect(self._update_model)
        self.completion_policy.currentIndexChanged.connect(self.settings_changed)
        for combo in (self.entry_policy, self.buy_ttl, self.exit_reprice):
            combo.currentIndexChanged.connect(self.settings_changed)
        for checkbox in (*self.mode_checks.values(), *self.cost_checks.values()):
            checkbox.toggled.connect(self.settings_changed)
        self._update_source_note()
        self._update_model()

    def _update_model(self):
        self.confirmation.setEnabled(self.model.currentData() == "stroke_proxy")
        self.completion_policy.setEnabled(self.model.currentData() == "recursive_completed_subset")
        self.settings_changed.emit()

    def _load_confirmation_preset(self):
        corrected = self.confirmation.currentData() == "retest"
        for combo, value in ((self.entry_policy, "validated" if corrected else "legacy"),
                             (self.buy_ttl, 2 if corrected else None), (self.exit_reprice, 1 if corrected else None)):
            combo.blockSignals(True)
            combo.setCurrentIndex(combo.findData(value))
            combo.blockSignals(False)
        self.settings_changed.emit()

    def _update_source_note(self):
        self.data_note.setText("使用已缓存日 K，不联网。" if self.period.currentData() == "1d" else
                               "后台获取5分钟历史；30/60分钟只用已收盘聚合信号，统一5分钟撮合。公开历史范围写入报告。")

    def settings(self):
        return {"interval": self.period.currentData(), "start": self.start_date.date().toString("yyyy-MM-dd"),
                "model": self.model.currentData(),
                "completion_policy": self.completion_policy.currentData(),
                "confirmation": self.confirmation.currentData(), "entry_policy": self.entry_policy.currentData(),
                "buy_order_ttl_bars": self.buy_ttl.currentData(), "exit_reprice_bars": self.exit_reprice.currentData(),
                "end": self.end_date.date().toString("yyyy-MM-dd"),
                "initial_cash": self.initial_cash.value(),
                "modes": [mode for mode, checkbox in self.mode_checks.items() if checkbox.isChecked()],
                "costs_bps": [cost for cost, checkbox in self.cost_checks.items() if checkbox.isChecked()]}


class BacktestWorker(QThread):
    progress = Signal(str)
    completed = Signal(str, str)

    def __init__(self, dataset: dict[str, list], mode: str, output_dir: Path, parent=None,
                 *, order_quantities: dict | None = None, lot_rules: dict | None = None,
                 modes: list[str] | None = None, start: str = "2024-10-01", end: str | None = None,
                 initial_cash: float = 500000, costs_bps: list[float] | None = None,
                 interval: str = "1d", minute_fetcher=None, confirmation: str = "retest",
                 entry_policy: str | None = None, buy_order_ttl_bars=_UNSET, exit_reprice_bars=_UNSET,
                 corporate_actions_by_code: dict | None = None, source_metadata_by_code: dict | None = None,
                 model: str = "stroke_proxy", completion_policy: str = "first_completed_return"):
        super().__init__(parent)
        chosen_modes = list(dict.fromkeys(modes if modes is not None else [mode]))
        costs = list(dict.fromkeys(float(value) for value in (costs_bps if costs_bps is not None else [15, 30])))
        end = end or datetime.now(timezone(timedelta(hours=8))).date().isoformat()
        if date.fromisoformat(start) > date.fromisoformat(end):
            raise ValueError("开始日期不能晚于结束日期")
        if not chosen_modes or any(value not in MODE_LABELS for value in chosen_modes):
            raise ValueError("请至少选择一种现有回测模式")
        if not costs or any(not math.isfinite(value) or value < 0 for value in costs):
            raise ValueError("请至少选择一种有效的单边成本")
        if not math.isfinite(initial_cash) or initial_cash <= 0:
            raise ValueError("初始资金必须是大于 0 的有效数字")
        if interval not in INTERVAL_LABELS:
            raise ValueError("回测周期必须是日线、5、30 或 60 分钟")
        if confirmation not in ("legacy", "retest"):
            raise ValueError("买点确认规则必须为旧版或回试确认")
        if model not in ("stroke_proxy", "recursive_completed_subset"):
            raise ValueError("请选择有效的结构模型")
        if completion_policy not in COMPLETION_LABELS:
            raise ValueError("请选择有效的递归分解方式")
        if entry_policy is None:
            entry_policy = "validated" if confirmation == "retest" else "legacy"
        if entry_policy not in ("legacy", "validated"):
            raise ValueError("入场规则必须为旧版或保护价检查")
        if buy_order_ttl_bars is _UNSET:
            buy_order_ttl_bars = 2 if confirmation == "retest" else None
        if exit_reprice_bars is _UNSET:
            exit_reprice_bars = 1 if confirmation == "retest" else None
        for value in (buy_order_ttl_bars, exit_reprice_bars):
            if value is not None and (isinstance(value, bool) or not isinstance(value, int) or value < 1):
                raise ValueError("委托 K 线数必须是正整数或不超时")
        self.dataset = deepcopy(dataset)
        self.minute_fetcher = minute_fetcher
        self.settings = {"interval": interval, "start": start, "end": end, "modes": chosen_modes,
                         "model": model,
                         "completion_policy": completion_policy,
                         "confirmation": confirmation, "entry_policy": entry_policy,
                         "buy_order_ttl_bars": buy_order_ttl_bars, "exit_reprice_bars": exit_reprice_bars,
                         "initial_cash": initial_cash, "costs_bps": costs}
        # Never overwrite an earlier experiment, even for rapid repeated clicks.
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
        self.output_dir = Path(output_dir) / f"{stamp}-{uuid4().hex[:8]}"
        self.order_quantities = dict(order_quantities or {})
        self.lot_rules = dict(lot_rules or {})
        self.corporate_actions_by_code = deepcopy(corporate_actions_by_code or {})
        self.source_metadata_by_code = deepcopy(source_metadata_by_code or {})

    def _check_cancelled(self):
        if self.isInterruptionRequested():
            raise InterruptedError("回测已取消，已完成的结果保留在本次报告目录")

    def run(self) -> None:
        interval = self.settings["interval"]
        execution_interval = "1d" if interval == "1d" else "5m"
        asof = datetime.now(timezone(timedelta(hours=8)))
        manifest = {"status": "running", "settings": self.settings,
                    "started_at": datetime.now().isoformat(timespec="seconds"),
                    "data_provider": ("应用本地日 K 缓存（未联网；前复权价格使用当前调整因子）" if interval == "1d"
                                      else "匿名公开分钟历史（按股票记录实际来源、复权口径与有限范围）"),
                    "order_quantities": self.order_quantities, "lot_rules": self.lot_rules,
                    "symbols": {}, "result_files": [], "diagnostic_files": [], "errors": []}
        manifest["settings"] = {**self.settings, "execution_interval": execution_interval,
                                "actual_confirmation": "completed_lower_type" if self.settings["model"] == "recursive_completed_subset"
                                else self.settings["confirmation"]}
        results, error, session = [], "", None
        try:
            self.output_dir.mkdir(parents=True, exist_ok=False)
            (self.output_dir / "settings.json").write_text(json.dumps(self.settings, ensure_ascii=False, indent=2), encoding="utf-8")
            # The panel already applies the exchange-aware completed_bars
            # filter. Preserve a completed bar from today's closed session;
            # only reject future calendar dates here.
            before = min(asof.date(), date.fromisoformat(self.settings["end"])) + timedelta(days=1)
            manifest["as_of_exclusive"] = before.isoformat()
            if interval != "1d":
                minute_fetcher = self.minute_fetcher
                if minute_fetcher is None:
                    from minute_history import fetch_minute_history
                    minute_fetcher = fetch_minute_history
                session = requests.Session()
            for code, source in self.dataset.items():
                self._check_cancelled()
                source_metadata = dict(self.source_metadata_by_code.get(code, {}))
                if interval != "1d":
                    self.progress.emit(f"正在匿名获取 {code} · {INTERVAL_LABELS[interval]} 历史")
                    try:
                        source, source_metadata = minute_fetcher(code, "5m", session=session, asof=asof)
                        self._check_cancelled()
                        (self.output_dir / f"{code}-source.json").write_text(json.dumps(
                            {"bars": source, "metadata": source_metadata}, ensure_ascii=False, indent=2), encoding="utf-8")
                    except InterruptedError:
                        raise
                    except Exception as exc:
                        self._check_cancelled()
                        attempts = getattr(exc, "attempts", [])
                        manifest["symbols"][code] = {"status": "failed", "interval": interval, "error": str(exc),
                                                     "source_metadata": {"provider_attempts": attempts}}
                        manifest["errors"].append({"code": code, "stage": "minute_history", "error": str(exc),
                                                   "provider_attempts": attempts})
                        continue
                raw = [asdict(row) if is_dataclass(row) else dict(row) for row in source]
                if interval == "1d":
                    for row in raw:
                        row.setdefault("amount", 0)
                        row.setdefault("volume", 0)
                try:
                    bars, quality = (validate(raw, before) if interval == "1d" else
                                     validate_minute_rows(raw, before, asof, execution_interval))
                except (ValueError, TypeError, KeyError) as exc:
                    manifest["symbols"][code] = {"status": "failed", "interval": interval,
                                                 "source_metadata": source_metadata, "error": str(exc)}
                    manifest["errors"].append({"code": code, "error": str(exc)})
                    continue
                if not bars or not any(row["date"] >= self.settings["start"] for row in bars):
                    manifest["symbols"][code] = {"status": "failed", "interval": interval, "source_metadata": source_metadata,
                                                 "error": "所选日期范围内没有有效且已结束的 K 线；公开分钟历史可能不覆盖该时段"}
                    manifest["errors"].append({"code": code, "error": manifest["symbols"][code]["error"]})
                    continue
                metadata = {"symbol": code, "status": "ok", "name": NAMES.get(code, code), "bars": len(bars),
                            "first_date": bars[0]["date"], "last_date": bars[-1]["date"],
                            "provider": source_metadata.get("provider", "Application daily cache"), "quality": quality,
                            "adjustment": source_metadata.get("adjustment", "qfq" if interval == "1d" else "unspecified"),
                            "interval": interval, "source_metadata": source_metadata,
                            "as_of_exclusive": before.isoformat()}
                if interval != "1d" and bars[0]["date"][:10] > self.settings["start"]:
                    metadata["coverage_warning"] = "请求起点早于公开源实际可用历史；仅回放报告列出的实际区间，未补造缺失数据。"
                try:
                    actions, action_warnings = actions_for_data(code, metadata["adjustment"], bars[-1]["date"],
                        explicit=self.corporate_actions_by_code.get(code))
                    if interval != "1d" and metadata["adjustment"] not in ("none", "raw", "unadjusted"):
                        raise ValueError("分钟统一撮合需要明确原价5分钟输入，不能用前复权或口径未明数据。")
                    signal_bars, prepared_actions = prepare_prices(bars, actions) if actions else (bars, [])
                    if interval != "1d":
                        signal_bars = aggregate_signal_bars(signal_bars, code, interval)
                        if not signal_bars:
                            raise ValueError("没有覆盖完整会话网格的信号K线；不跨缺口或午休补造聚合K。")
                except (ValueError, TypeError, KeyError) as exc:
                    manifest["errors"].append({"code": code, "stage": "corporate_actions", "error": str(exc)})
                    manifest["symbols"][code] = {**metadata, "status": "failed", "error": str(exc)}
                    continue
                metadata["corporate_actions"] = prepared_actions
                metadata["corporate_action_warnings"] = action_warnings
                metadata["signal_price_basis"] = "past effective distributions only; raw fills" if prepared_actions else metadata["adjustment"]
                metadata["execution_interval"] = execution_interval
                metadata["signal_interval"] = interval
                metadata["signal_bars"] = len(signal_bars)
                manifest["symbols"][code] = metadata
                # The exact input makes future audits independent of cache refreshes.
                (self.output_dir / f"{code}-bars.json").write_text(json.dumps(bars, ensure_ascii=False, indent=2), encoding="utf-8")
                cache = {}
                def analyze_selected(rows, mode, confirmation=self.settings["confirmation"]):
                    if self.settings["model"] == "recursive_completed_subset":
                        return analyze_recursive_chan(rows, mode=mode, precision=interval,
                                                      completion_policy=self.settings["completion_policy"])
                    return analyze_chan(rows, mode=mode, confirmation=confirmation)
                def signal_fn(prefix, mode, *, confirmation=self.settings["confirmation"]):
                    self._check_cancelled()  # Check even when a second cost hits the cache.
                    key = (len(prefix), mode, confirmation)
                    if key not in cache:
                        response = analyze_selected(prefix, mode=mode, confirmation=confirmation)
                        # The ledger only consumes this close's executable
                        # events and status, not the full candidate timeline.
                        cache[key] = {"signals": response.get("signals", []), "status": response.get("status")}
                    return cache[key]
                for mode in self.settings["modes"]:
                    self._check_cancelled()
                    cache.clear()
                    self.progress.emit(f"正在整理 {code} · {MODE_LABELS[mode]} 的结构诊断")
                    diagnostics = build_chan_research(signal_bars, mode=mode, start=self.settings["start"], end=self.settings["end"],
                                                       interval=interval, confirmation=self.settings["confirmation"], model=self.settings["model"],
                                                       completion_policy=self.settings["completion_policy"])
                    self._check_cancelled()
                    diagnostic_file = f"{code}-{mode}-diagnostics.json"
                    (self.output_dir / diagnostic_file).write_text(json.dumps(diagnostics, ensure_ascii=False, indent=2), encoding="utf-8")
                    manifest["diagnostic_files"].append(diagnostic_file)
                    if interval != "1d" or self.settings["model"] == "recursive_completed_subset":
                        # The native strategy journals confirmations as observed.
                        # Only this completed higher bar's events are accessible
                        # at a raw 5m close; execution remains on the next 5m bar.
                        fixed_analysis = analyze_selected(signal_bars, mode=mode)
                        journal = fixed_analysis.get("signal_history", fixed_analysis.get("signals", []))
                        by_time = {}
                        for event in journal:
                            by_time.setdefault(event["confirmed_date"], []).append(event)
                        known_centers = [event["confirmed_date"] for event in fixed_analysis.get("center_history", [])]
                        first_center = min(known_centers, default=None)
                        observed_times = tuple(row["date"] for row in signal_bars)
                        def signal_fn(prefix, mode, *, _events=by_time, _first=first_center, _times=observed_times):
                            self._check_cancelled()
                            stamp = prefix[-1]["date"]
                            events = deepcopy(_events.get(stamp, []))
                            return {"signals": events, "status": events[-1].get("status", "confirmed") if events else
                                    ("insufficient_data" if bisect_right(_times, stamp) < 3 else
                                     "observing" if _first and _first <= stamp else "forming_structure")}
                    for cost in self.settings["costs_bps"]:
                        self._check_cancelled()
                        self.progress.emit(f"正在回测 {code} · {MODE_LABELS[mode]} · 单边成本 {cost:g} bp")
                        try:
                            result = run_backtest(bars, code, mode=mode, start=self.settings["start"], end=self.settings["end"],
                                                  initial_cash=self.settings["initial_cash"], cost_bps=cost, signal_fn=signal_fn,
                                                  order_quantity=self.order_quantities.get(code), lot_rule=self.lot_rules.get(code),
                                                  interval=execution_interval, confirmation=self.settings["confirmation"],
                                                  entry_policy=self.settings["entry_policy"],
                                                  buy_order_ttl_bars=self.settings["buy_order_ttl_bars"],
                                                  exit_reprice_bars=self.settings["exit_reprice_bars"],
                                                  corporate_actions=actions)
                        except InterruptedError:
                            raise
                        except (ValueError, TypeError, KeyError) as exc:
                            manifest["errors"].append({"code": code, "mode": mode, "cost_bps": cost, "error": str(exc)})
                            continue
                        self._check_cancelled()
                        result["data_metadata"] = metadata
                        result["name"] = metadata["name"]
                        result["model"] = self.settings["model"]
                        result["signal_interval"] = interval
                        result["execution_interval"] = execution_interval
                        result["assumptions"]["model"] = self.settings["model"]
                        result["assumptions"]["ledger_confirmation"] = self.settings["confirmation"]
                        result["assumptions"]["signal_interval"] = interval
                        result["assumptions"]["execution_interval"] = execution_interval
                        if self.settings["model"] == "recursive_completed_subset":
                            result["assumptions"]["confirmation"] = "completed_lower_type"
                            result["assumptions"]["completion_scope"] = diagnostics["completion_scope"]
                            result["assumptions"]["completion_policy"] = self.settings["completion_policy"]
                            result["assumptions"]["actual_model"] = diagnostics.get("actual_model")
                        result["strategy_diagnostics"] = diagnostics
                        attach_performance_period(result, metadata)
                        results.append(result)
                        filename = f"{code}-{mode}-{cost:g}bp.json"
                        (self.output_dir / filename).write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
                        manifest["result_files"].append(filename)
            if not results:
                raise ValueError("没有可用的回测结果；请检查日期、历史范围及股数，具体原因见本次报告")
            self._check_cancelled()
            manifest["status"] = "completed_with_errors" if manifest["errors"] else "completed"
            if manifest["errors"]:
                error = "部分股票或参数未完成，具体原因见本次报告及 manifest.json"
        except InterruptedError as exc:
            manifest["status"], error = "cancelled", str(exc)
        except Exception as exc:
            manifest["status"], error = "failed", f"{type(exc).__name__}: {exc}"
        finally:
            if session is not None:
                session.close()
        manifest["error"] = error
        manifest["finished_at"] = datetime.now().isoformat(timespec="seconds")
        report = self.output_dir / "策略回测报告.html"
        try:
            (self.output_dir / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
            render_report(manifest, results, report, self.settings["start"])
        except Exception as exc:
            self.completed.emit("", f"{error + '；' if error else ''}报告保存失败：{exc}")
            return
        self.completed.emit(str(report.resolve()), error)
