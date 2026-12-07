"""Offline research UI: isolated parameters, causal ranges, reusable work, cancellation."""
from copy import deepcopy
from datetime import date, datetime
import json
from pathlib import Path
import tempfile
import threading
import time
import traceback
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from PySide6.QtCore import QDate
from PySide6.QtWidgets import QApplication, QWidget

import strategy_backtest_ui as backtest_ui
import local_strategy_panel as panel_module
from local_strategy_panel import LocalStrategyPanel
from strategy_backtest import run_backtest


def bars():
    return [{"date": f"2025-09-{day:02d}", "open": 10., "high": 11., "low": 9.,
             "close": 10., "volume": 1000., "amount": 10000.} for day in (1, 2, 3, 4, 5)]


class FixtureWindow(QWidget):
    def __init__(self):
        super().__init__()
        self.account = {"cash": 76543.21, "lots": [{"code": "sh600000", "qty": 100}],
                        "pending_orders": [{"id": "fixture", "status": "ACTIVE", "local_auto_event_id": "done"}],
                        "strategy_settings": {"local_mode": "third_buy", "local_auto_submit": True,
                                              "local_order_quantities": {"sh600000": 200},
                                              "local_auto_events": {"done": "2025-08-31"}}}
        self.store = SimpleNamespace(data=self.account, save=Mock(),
                                     strategy_config=lambda: self.account["strategy_settings"],
                                     order_rule=lambda code: (100, 100, "fixture"))
        self.strategy_code_universe = lambda: ["sh600000"]
        self.daily_kline_dicts = lambda code: bars()


class BacktestWorkspaceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        build = Path(__file__).resolve().parents[1] / "build"
        build.mkdir(exist_ok=True)
        self.temp = tempfile.TemporaryDirectory(prefix="test-backtest-workspace-", dir=build)
        self.output = Path(self.temp.name)
        self.workers, self.widgets, self.gates = [], [], []
        self.qt_errors = []
        patch("sys.excepthook", side_effect=lambda kind, value, tb:
              self.qt_errors.append("".join(traceback.format_exception(kind, value, tb)))).start()
        self.network = patch("requests.Session.request", side_effect=AssertionError("Network forbidden in research tests")).start()

    def tearDown(self):
        for worker in self.workers:
            if worker.isRunning():
                worker.requestInterruption()
        for gate in self.gates:
            gate.set()
        for worker in self.workers:
            self.pump(lambda worker=worker: not worker.isRunning())
        for widget in self.widgets:
            widget.close()
            widget.deleteLater()
        self.app.processEvents()
        try:
            self.network.assert_not_called()
            self.assertEqual(self.qt_errors, [], "Unhandled Qt slot exception(s):\n" + "\n".join(self.qt_errors))
        finally:
            patch.stopall()
            self.temp.cleanup()

    def pump(self, predicate, timeout=3):
        deadline = time.monotonic() + timeout
        while not predicate() and time.monotonic() < deadline:
            self.app.processEvents()
            time.sleep(.002)
        self.app.processEvents()
        self.assertTrue(predicate(), "Qt task did not complete within test deadline")

    def launch(self, worker):
        self.workers.append(worker)
        result = []
        worker.completed.connect(lambda path, error: result.append((path, error)))
        worker.start()
        self.pump(lambda: bool(result) and not worker.isRunning())
        return result[0]

    def test_panel_parameters_and_reports_are_separate_from_live_account(self):
        host = FixtureWindow()
        panel = LocalStrategyPanel(host)
        self.widgets.append(host)
        before = deepcopy(host.account)
        # A bad cache row after the requested end must not discard earlier bars.
        cache_rows = bars()
        cache_rows[-1]["high"] = 1
        host.daily_kline_dicts = lambda code: cache_rows
        controls = panel.backtest_settings
        controls.start_date.setDate(QDate(2025, 9, 2))
        controls.end_date.setDate(QDate(2025, 9, 4))
        controls.initial_cash.setValue(120000)
        for checkbox in controls.mode_checks.values():
            checkbox.setChecked(True)
        self.assertEqual({k: v for k, v in host.account.items() if k != "backtest_settings"}, before)
        self.assertEqual(host.account["backtest_settings"]["modes"], list(backtest_ui.MODE_LABELS))
        self.assertEqual(panel.mode.currentData(), "third_buy")
        self.assertTrue(panel.automatic.isChecked())
        observed = []
        def signal(prefix, mode, *, confirmation="retest"):
            observed.append((mode, len(prefix), prefix[-1]["date"]))
            return {"signals": [], "status": "fixture_wait"}
        with patch("StockTradingSim.runtime_dir", return_value=str(self.output)), \
                patch.object(panel, "_calendar", return_value={}), \
                patch.object(backtest_ui, "analyze_chan", side_effect=signal), \
                patch.object(backtest_ui, "build_chan_research", wraps=backtest_ui.build_chan_research) as diagnostics:
            panel.start_backtest()
            self.workers.append(panel.worker)
            self.assertFalse(panel.run_button.isEnabled())
            self.assertFalse(controls.isEnabled())
            self.pump(lambda: not panel.worker.isRunning() and panel.run_button.isEnabled())
            first = Path(host.account["backtest_settings"]["last_report"])
            first_bytes = first.read_bytes()
            report_text = first_bytes.decode("utf-8")
            self.assertIn("买点数量与结构诊断", report_text)
            self.assertIn("120,000.00", report_text)
            self.assertIn("2025-09-04", report_text)
            self.assertNotIn("AIStockSim 3.3", report_text)
            manifest = json.loads((first.parent / "manifest.json").read_text(encoding="utf-8"))
            self.assertEqual(manifest["status"], "completed")
            self.assertEqual(manifest["settings"]["confirmation"], "retest")
            self.assertEqual(manifest["settings"]["entry_policy"], "validated")
            self.assertEqual(manifest["settings"]["buy_order_ttl_bars"], 2)
            self.assertEqual(manifest["settings"]["exit_reprice_bars"], 1)
            self.assertEqual(len(manifest["result_files"]), 6)
            self.assertEqual(len(manifest["diagnostic_files"]), 3)
            self.assertEqual(diagnostics.call_count, 3)
            self.assertEqual(len(observed), 9)  # Three modes × three test bars; costs share signals.
            self.assertTrue(all(item[2] <= "2025-09-04" for item in observed))
            for filename in manifest["result_files"]:
                result = json.loads((first.parent / filename).read_text(encoding="utf-8"))
                self.assertEqual(result["assumptions"]["initial_cash"], 120000)
                self.assertEqual(result["assumptions"]["order_quantity"], 200)
                self.assertEqual(result["assumptions"]["confirmation"], "retest")
                self.assertEqual(result["assumptions"]["entry_policy"], "validated")
                self.assertEqual(result["assumptions"]["buy_order_ttl_bars"], 2)
                self.assertEqual(result["assumptions"]["exit_reprice_bars"], 1)
                self.assertEqual(result["counters"]["warmup_bars"], 1)
                self.assertEqual(result["equity_curve"][-1]["date"], "2025-09-04")
                self.assertEqual(result["strategy_diagnostics"]["window"]["last_bar"], "2025-09-04")
            self.workers.remove(panel.worker)
            panel.start_backtest()
            self.workers.append(panel.worker)
            self.pump(lambda: not panel.worker.isRunning() and panel.run_button.isEnabled())
            second = Path(host.account["backtest_settings"]["last_report"])
            self.assertNotEqual(first.parent, second.parent)
            self.assertEqual(first.read_bytes(), first_bytes)
        self.assertEqual({k: v for k, v in host.account.items() if k != "backtest_settings"}, before)
        reopened = LocalStrategyPanel(host)
        self.assertEqual(reopened.backtest_settings.settings(), controls.settings())
        with patch("os.startfile", create=True) as opener:
            reopened.open_backtest()
            opener.assert_called_once_with(str(second))

    def test_end_date_truncates_before_signal_and_input_snapshot_is_auditable(self):
        source = {"sh600000": bars()}
        worker = backtest_ui.BacktestWorker(source, "third_buy", self.output, start="2025-09-02",
                                            end="2025-09-03", initial_cash=12345, costs_bps=[15])
        source["sh600000"][1]["close"] = 999  # Caller mutation must not enter the snapshot.
        seen = []
        def signal(prefix, mode, *, confirmation="retest"):
            seen.append(deepcopy(prefix))
            return {"signals": [], "status": "fixture"}
        with patch.object(backtest_ui, "analyze_chan", side_effect=signal):
            path, error = self.launch(worker)
        self.assertFalse(error)
        self.assertEqual([prefix[-1]["date"] for prefix in seen], ["2025-09-02", "2025-09-03"])
        self.assertEqual(seen[0][0]["date"], "2025-09-01")
        persisted = json.loads((Path(path).parent / "sh600000-bars.json").read_text(encoding="utf-8"))
        self.assertEqual([row["date"] for row in persisted], ["2025-09-01", "2025-09-02", "2025-09-03"])
        self.assertEqual(persisted[1]["close"], 10)

    def test_cancel_on_cached_second_cost_keeps_completed_json_and_partial_report(self):
        worker = backtest_ui.BacktestWorker({"sh600000": bars()}, "third_buy", self.output,
                                            start="2025-09-01", end="2025-09-05", costs_bps=[15, 30])
        gate, entered = threading.Event(), threading.Event()
        self.gates.append(gate)
        def replay(*args, **kwargs):
            if kwargs["cost_bps"] == 30:
                entered.set()
                if not gate.wait(2):
                    raise TimeoutError("fixture gate")
            return run_backtest(*args, **kwargs)
        completed = []
        worker.completed.connect(lambda path, error: completed.append((path, error)))
        with patch.object(backtest_ui, "run_backtest", side_effect=replay), \
                patch.object(backtest_ui, "analyze_chan", return_value={"signals": [], "status": "fixture"}) as analyzer:
            self.workers.append(worker)
            worker.start()
            self.pump(entered.is_set)
            worker.requestInterruption()
            gate.set()
            self.pump(lambda: bool(completed) and not worker.isRunning())
            self.assertEqual(analyzer.call_count, 5)
        path, error = completed[0]
        self.assertIn("取消", error)
        self.assertTrue(Path(path).is_file())
        self.assertIn("已取消，仅显示已完成部分", Path(path).read_text(encoding="utf-8"))
        manifest = json.loads((Path(path).parent / "manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(manifest["status"], "cancelled")
        self.assertEqual(manifest["result_files"], ["sh600000-third_buy-15bp.json"])
        self.assertFalse((Path(path).parent / "sh600000-third_buy-30bp.json").exists())

    def test_invalid_selection_and_empty_period_have_explicit_diagnostics(self):
        for options in ({"modes": []}, {"costs_bps": []}, {"initial_cash": 0},
                        {"start": "2025-09-05", "end": "2025-09-01"}, {"interval": "2m"},
                        {"confirmation": "other"}, {"entry_policy": "other"}, {"buy_order_ttl_bars": 0},
                        {"exit_reprice_bars": False}, {"buy_order_ttl_bars": 1.5}, {"completion_policy": "unknown"}):
            with self.assertRaises(ValueError):
                backtest_ui.BacktestWorker({}, "third_buy", self.output, **options)
        worker = backtest_ui.BacktestWorker({"sh600000": bars()}, "third_buy", self.output,
                                            start="2025-10-01", end="2025-10-02")
        path, error = self.launch(worker)
        self.assertTrue(error)
        manifest = json.loads((Path(path).parent / "manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(manifest["status"], "failed")
        self.assertIn("所选日期范围", manifest["symbols"]["sh600000"]["error"])
        self.assertEqual(manifest["result_files"], [])

    def test_saved_recursive_experiment_keeps_legacy_partition_and_new_selection_persists(self):
        controls = backtest_ui.BacktestSettingsWidget({"model": "recursive_completed_subset"})
        self.widgets.append(controls)
        self.assertEqual(controls.completion_policy.currentData(), "preserve_trend")
        self.assertTrue(controls.completion_policy.isEnabled())
        controls.completion_policy.setCurrentIndex(controls.completion_policy.findData("first_completed_return"))
        restored = backtest_ui.BacktestSettingsWidget(controls.settings())
        self.widgets.append(restored)
        self.assertEqual(restored.completion_policy.currentData(), "first_completed_return")
        fresh = backtest_ui.BacktestSettingsWidget()
        self.widgets.append(fresh)
        self.assertEqual(fresh.model.currentData(), "stroke_proxy")
        self.assertFalse(fresh.completion_policy.isEnabled())
        self.assertEqual(fresh.completion_policy.currentData(), "first_completed_return")

    def test_recursive_worker_uses_the_requested_partition_in_ledger_and_diagnostics(self):
        for policy, scope in (("first_completed_return", "first_completed_return_partition_subset"),
                              ("preserve_trend", "directional_reversal_completion_subset")):
            worker = backtest_ui.BacktestWorker({"sh600000": bars()}, "third_buy", self.output,
                model="recursive_completed_subset", completion_policy=policy,
                start="2025-09-01", end="2025-09-05", costs_bps=[15])
            path, error = self.launch(worker)
            self.assertFalse(error)
            result = json.loads((Path(path).parent / "sh600000-third_buy-15bp.json").read_text(encoding="utf-8"))
            self.assertEqual(result["assumptions"]["completion_policy"], policy)
            self.assertEqual(result["assumptions"]["completion_scope"], scope)
            self.assertEqual(result["strategy_diagnostics"]["completion_policy"], policy)
            self.assertIn(backtest_ui.COMPLETION_LABELS[policy], Path(path).read_text(encoding="utf-8"))

    def test_minute_periods_fetch_off_gui_fill_next_bar_and_keep_whole_end_date(self):
        gui_thread = threading.get_ident()
        for interval, count, confirmed_time in (("5m", 1, "09:35"), ("30m", 6, "10:00"), ("60m", 12, "10:30")):
            with self.subTest(interval=interval):
                observed = []
                times = tuple(f"{minute//60:02d}:{minute%60:02d}" for minute in range(575,575+5*(count+1),5))
                minute_rows = [{**bars()[0], "date": "2025-09-01 " + stamp, "interval": "5m"} for stamp in times]
                minute_rows.append({**bars()[0], "date": "2025-09-02 " + times[0], "interval": "5m"})
                def fetch(code, requested_interval, *, session, asof):
                    self.assertNotEqual(threading.get_ident(), gui_thread)
                    self.assertEqual((code, requested_interval), ("sh600000", "5m"))
                    return minute_rows, {"provider": "fixture public minute", "adjustment": "none",
                                         "first_date": minute_rows[0]["date"], "last_date": minute_rows[-1]["date"],
                                         "warnings": ["仅合成有限历史"]}
                def signal(prefix, mode, *, confirmation="retest"):
                    observed.append([row["date"] for row in prefix])
                    stamp = "2025-09-01 " + confirmed_time
                    event = {"signal": "buy", "kind": "third_buy", "signal_id": "buy:" + stamp,
                             "confirmed_date": stamp, "reference_price": 10, "stop_price": 8}
                    return {"signals": [event] if prefix[-1]["date"] == stamp else [], "signal_history": [event], "status": "fixture"}
                session = SimpleNamespace(close=Mock())
                worker = backtest_ui.BacktestWorker({"sh600000": []}, "third_buy", self.output,
                    interval=interval, start="2025-09-01", end="2025-09-01", minute_fetcher=fetch, costs_bps=[15, 30])
                with patch.object(backtest_ui, "analyze_chan", side_effect=signal), \
                        patch.object(backtest_ui.requests, "Session", return_value=session):
                    path, error = self.launch(worker)
                self.assertFalse(error)
                session.close.assert_called_once()
                folder = Path(path).parent
                manifest = json.loads((folder / "manifest.json").read_text(encoding="utf-8"))
                self.assertEqual(manifest["settings"]["interval"], interval)
                self.assertEqual(len(observed), 1)  # One immutable journal shared across costs.
                self.assertTrue(all(stamp.startswith("2025-09-01 ") for prefix in observed for stamp in prefix))
                for filename in manifest["result_files"]:
                    result = json.loads((folder / filename).read_text(encoding="utf-8"))
                    self.assertEqual(result["interval"], "5m")
                    self.assertEqual(result["signal_interval"], interval)
                    self.assertEqual(result["orders"][0]["created_date"], "2025-09-01 " + confirmed_time)
                    self.assertEqual(result["orders"][0]["fill_date"], "2025-09-01 " + times[count])
                    self.assertEqual(result["equity_curve"][-1]["date"], "2025-09-01 " + times[-1])
                snapshot = json.loads((folder / "sh600000-bars.json").read_text(encoding="utf-8"))
                received = json.loads((folder / "sh600000-source.json").read_text(encoding="utf-8"))
                self.assertEqual(len(snapshot), count+1)
                self.assertEqual(len(received["bars"]), count+2)
                self.assertEqual(received["metadata"]["adjustment"], "none")

    def test_minute_panel_does_not_require_daily_cache_or_change_live_settings(self):
        host = FixtureWindow()
        panel = LocalStrategyPanel(host)
        self.widgets.append(host)
        before = deepcopy(host.account)
        host.daily_kline_dicts = Mock(side_effect=AssertionError("Minute research must not use daily bars"))
        controls = panel.backtest_settings
        self.assertEqual(controls.period.currentData(), "1d")
        controls.period.setCurrentIndex(controls.period.findData("30m"))
        controls.start_date.setDate(QDate(2025, 9, 1))
        controls.end_date.setDate(QDate(2025, 9, 1))
        controls.cost_checks[30].setChecked(False)
        self.assertEqual(host.account["backtest_settings"]["interval"], "30m")
        self.assertIn("获取历史", panel.run_button.text())
        received = []
        def fetch(code, interval, **kwargs):
            received.append((code, interval))
            return [{**bars()[0], "date": "2025-09-01 "+stamp} for stamp in ("09:35","09:40","09:45","09:50","09:55","10:00")], {
                "provider": "fixture", "warnings": ["recent finite history"], "adjustment": "none"}
        with patch("StockTradingSim.runtime_dir", return_value=str(self.output)), \
                patch.object(panel, "_calendar", side_effect=AssertionError("No calendar IO needed for minute source")), \
                patch.object(panel_module, "BacktestWorker", side_effect=lambda *args, **kwargs:
                             backtest_ui.BacktestWorker(*args, **kwargs, minute_fetcher=fetch)):
            panel.start_backtest()
            self.workers.append(panel.worker)
            self.pump(lambda: not panel.worker.isRunning() and panel.run_button.isEnabled())
        self.assertEqual(received, [("sh600000", "5m")])
        self.assertEqual({key: value for key, value in host.account.items() if key != "backtest_settings"}, before)
        reopened = LocalStrategyPanel(host)
        self.assertEqual(reopened.backtest_settings.period.currentData(), "30m")
        self.assertEqual(reopened.mode.currentData(), "third_buy")
        self.assertTrue(reopened.automatic.isChecked())

    def test_minute_cancel_after_fetch_stops_remaining_symbols_and_closes_session(self):
        entered, gate = threading.Event(), threading.Event()
        self.gates.append(gate)
        received = []
        def fetch(code, interval, **kwargs):
            received.append(code)
            entered.set()
            if not gate.wait(2):
                raise TimeoutError("fixture gate")
            return [{**bars()[0], "date": "2025-09-01 10:00"}], {"provider": "fixture"}
        session = SimpleNamespace(close=Mock())
        worker = backtest_ui.BacktestWorker({"sh600000": [], "sh600001": []}, "third_buy", self.output,
            start="2025-09-01", end="2025-09-01", interval="30m", minute_fetcher=fetch)
        completed = []
        worker.completed.connect(lambda path, error: completed.append((path, error)))
        with patch.object(backtest_ui.requests, "Session", return_value=session):
            self.workers.append(worker)
            worker.start()
            self.pump(entered.is_set)
            worker.requestInterruption()
            gate.set()
            self.pump(lambda: bool(completed) and not worker.isRunning())
        self.assertEqual(received, ["sh600000"])
        session.close.assert_called_once()
        manifest = json.loads((Path(completed[0][0]).parent / "manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(manifest["status"], "cancelled")
        self.assertEqual(manifest["result_files"], [])

    def test_minute_source_failures_and_short_coverage_remain_visible_without_daily_fallback(self):
        from minute_history import MinuteHistoryError
        def fetch(code, interval, **kwargs):
            if code.startswith("hk"):
                raise MinuteHistoryError("fixture public source has no HK minute series", [
                    {"provider": "fixture-primary", "error": "fixture timeout"}])
            return [{**bars()[0], "date": "2025-09-03 10:00"}, {**bars()[0], "date": "2025-09-03 10:30"}], {
                "provider": "fixture", "adjustment": "none", "warnings": ["finite public history"]}
        # Daily values are deliberately supplied: unsupported minute symbols
        # must be reported as unavailable rather than falling back to daily.
        worker = backtest_ui.BacktestWorker({"sh600000": bars(), "hk01810": bars()}, "third_buy", self.output,
            start="2025-09-01", end="2025-09-05", interval="5m", minute_fetcher=fetch, costs_bps=[15])
        path, error = self.launch(worker)
        self.assertIn("部分", error)
        manifest = json.loads((Path(path).parent / "manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(manifest["status"], "completed_with_errors")
        self.assertIn("公开源实际可用历史", manifest["symbols"]["sh600000"]["coverage_warning"])
        self.assertIn("no HK minute series", manifest["symbols"]["hk01810"]["error"])
        self.assertEqual(manifest["symbols"]["hk01810"]["source_metadata"]["provider_attempts"][0]["error"], "fixture timeout")
        self.assertEqual(len(manifest["result_files"]), 1)
        self.assertFalse((Path(path).parent / "hk01810-bars.json").exists())

    def test_yahoo_hk_missing_turnover_is_not_zero_or_invalid_history(self):
        # Synthetic 5m observations preserve Yahoo's null turnover representation;
        # this fixture is not represented as an actual downloaded feed.
        observations = [
            {"code": "hk01810", "date": "2026-07-10 09:35", "open": 25.200000762939453,
             "high": 25.479999542236328, "low": 24.5, "close": 25.31999969482422,
             "volume": 44075331.0, "amount": None, "interval": "5m",
             "source": "Yahoo港股5分钟（不复权）", "duration_minutes": 5, "timestamp_semantics": "bar_end"},
            {"code": "hk01810", "date": "2026-07-10 09:40", "open": 25.31999969482422,
             "high": 26.059999465942383, "low": 25.239999771118164, "close": 25.920000076293945,
             "volume": 35661883.0, "amount": None, "interval": "5m",
             "source": "Yahoo港股5分钟（不复权）", "duration_minutes": 5, "timestamp_semantics": "bar_end"},
        ]
        observations[1].pop("amount")  # An absent optional field has the same meaning as null.
        metadata = {"provider": "Yahoo", "adjustment": "none", "volume_unit": "shares", "amount_unit": "HKD",
                    "source_timestamp_semantics": "bar_start", "timestamp_semantics": "bar_end",
                    "warnings": ["该源无成交额字段：amount=null，不用价格乘成交量杜撰成交额。"]}
        worker = backtest_ui.BacktestWorker({"hk01810": []}, "third_buy", self.output,
            interval="5m", start="2026-07-10", end="2026-07-10", costs_bps=[15],
            minute_fetcher=lambda *args, **kwargs: (observations, metadata))
        path, error = self.launch(worker)
        self.assertFalse(error)
        folder = Path(path).parent
        snapshot = json.loads((folder / "hk01810-bars.json").read_text(encoding="utf-8"))
        manifest = json.loads((folder / "manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(len(snapshot), 2)
        self.assertEqual([row["amount"] for row in snapshot], [None, None])
        self.assertEqual(snapshot[0]["volume"], observations[0]["volume"])
        self.assertEqual(manifest["symbols"]["hk01810"]["quality"]["invalid_rows"], [])
        self.assertEqual(manifest["symbols"]["hk01810"]["source_metadata"]["adjustment"], "none")
        result = json.loads((folder / manifest["result_files"][0]).read_text(encoding="utf-8"))
        self.assertEqual(result["counters"]["test_bars"], 2)
        for key, bad in (("amount", "not-a-number"), ("amount", float("nan")), ("amount", -1),
                         ("volume", None), ("volume", "not-a-number"), ("volume", float("inf"))):
            with self.subTest(key=key, bad=bad):
                clean, quality = backtest_ui.validate_minute_rows([{**observations[0], key: bad}],
                    date(2026, 7, 11), datetime(2026, 7, 11), "5m")
                self.assertEqual(clean, [])
                self.assertEqual(len(quality["invalid_rows"]), 1)
        missing_volume = dict(observations[0])
        missing_volume.pop("volume")
        clean, quality = backtest_ui.validate_minute_rows([missing_volume], date(2026, 7, 11), datetime(2026, 7, 11), "5m")
        self.assertEqual(clean, [])
        self.assertEqual(len(quality["invalid_rows"]), 1)

    def test_recursive_research_is_opt_in_and_records_its_actual_scope(self):
        host = FixtureWindow()
        panel = LocalStrategyPanel(host)
        self.widgets.append(host)
        before = deepcopy(host.account)
        panel.backtest_settings.model.setCurrentIndex(panel.backtest_settings.model.findData("recursive_completed_subset"))
        self.assertFalse(panel.backtest_settings.confirmation.isEnabled())
        self.assertEqual(host.account["backtest_settings"]["model"], "recursive_completed_subset")
        self.assertEqual({k:v for k,v in host.account.items() if k != "backtest_settings"}, before)
        worker = backtest_ui.BacktestWorker({"sh600000": bars()}, "first_second_third", self.output,
            model="recursive_completed_subset", start="2025-09-01", end="2025-09-05", costs_bps=[15])
        path, error = self.launch(worker)
        self.assertFalse(error)
        folder = Path(path).parent
        manifest = json.loads((folder / "manifest.json").read_text(encoding="utf-8"))
        result = json.loads((folder / manifest["result_files"][0]).read_text(encoding="utf-8"))
        self.assertEqual(result["assumptions"]["model"], "recursive_completed_subset")
        self.assertEqual(result["assumptions"]["confirmation"], "completed_lower_type")
        self.assertEqual(result["assumptions"]["completion_scope"], "first_completed_return_partition_subset")
        research = result["strategy_diagnostics"]
        self.assertEqual(research["confirmation"], "completed_lower_type")
        self.assertEqual(len(research["recursive_levels"]), 3)
        self.assertEqual(result["counters"]["entries"], 0)
        self.assertNotIn("proxy_level_not_recursive", [n["code"] for n in research["diagnostics"]])
        self.assertIn("保守", Path(path).read_text(encoding="utf-8"))

    def test_coarse_bars_cannot_be_mislabelled_as_five_minute_execution(self):
        rows = [{**bars()[0], "date": "2025-09-01 10:00", "interval": "30m"}]
        with self.assertRaisesRegex(ValueError, "周期"):
            backtest_ui.validate_minute_rows(rows, date(2025,9,2), datetime(2025,9,2), "5m")

    def test_confirmation_presets_are_explicit_persistent_and_do_not_change_live_controls(self):
        host = FixtureWindow()
        panel = LocalStrategyPanel(host)
        self.widgets.append(host)
        before = deepcopy(host.account)
        settings = panel.backtest_settings
        self.assertEqual(settings.model.currentData(), "stroke_proxy")
        self.assertEqual((settings.confirmation.currentData(), settings.entry_policy.currentData(),
                          settings.buy_ttl.currentData(), settings.exit_reprice.currentData()),
                         ("retest", "validated", 2, 1))
        settings.confirmation.setCurrentIndex(settings.confirmation.findData("legacy"))
        self.assertEqual((settings.entry_policy.currentData(), settings.buy_ttl.currentData(), settings.exit_reprice.currentData()),
                         ("legacy", None, None))
        old_worker = backtest_ui.BacktestWorker({}, "third_buy", self.output, confirmation="legacy")
        self.assertEqual(old_worker.settings["entry_policy"], "legacy")
        self.assertIsNone(old_worker.settings["buy_order_ttl_bars"])
        self.assertIsNone(old_worker.settings["exit_reprice_bars"])
        settings.confirmation.setCurrentIndex(settings.confirmation.findData("retest"))
        settings.buy_ttl.setCurrentIndex(settings.buy_ttl.findData(3))
        settings.exit_reprice.setCurrentIndex(settings.exit_reprice.findData(2))
        reopened = LocalStrategyPanel(host)
        self.assertEqual(reopened.backtest_settings.settings(), settings.settings())
        self.assertEqual(reopened.mode.currentData(), "third_buy")
        self.assertTrue(reopened.automatic.isChecked())
        self.assertEqual({key: value for key, value in host.account.items() if key != "backtest_settings"}, before)

    def test_live_retest_rejects_broken_protection_but_ignores_unclosed_bar_and_preserves_metadata(self):
        host = FixtureWindow()
        panel = LocalStrategyPanel(host)
        self.widgets.append(host)
        now = datetime(2025, 9, 3, 10)
        quote = SimpleNamespace(code="sh600000", name="合成证券", price=10, asof_date="2025-09-03", time_label="10:00:00")
        host.quote_cache = {"sh600000": quote}
        host.store.is_strategy_enabled = Mock(return_value=True)
        host.store.available_cash = Mock(return_value=100000)
        host.store.add_pending_order = Mock()
        host.risk_violations_for_order = Mock(return_value=[])
        rows = [{**bars()[0], "low": 9}, {**bars()[1], "low": 9.5}, {**bars()[2], "low": 8}]
        host.daily_kline_dicts = lambda code: rows
        event = {"signal": "buy", "signal_id": "retest-fixture", "pattern": "proxy_3buy", "kind": "third_buy",
                 "confirmed_date": "2025-09-01", "candidate_confirmed_date": "2025-08-29",
                 "stop_price": 9, "protection_kind": "candidate_retest_low", "reference_price": 10}
        before = deepcopy(host.account)
        with patch.object(panel_module, "analyze_chan", return_value=event) as analyzer, \
                patch("StockTradingSim.trading_time_error", return_value=None):
            valid = panel._candidate("sh600000", now, {})
            self.assertTrue(valid["eligible"])  # Today's low is not a closed daily observation.
            self.assertEqual(analyzer.call_args.kwargs["confirmation"], "retest")
            panel._submit(valid)
            metadata = host.store.add_pending_order.call_args.kwargs["metadata"]
            self.assertEqual(metadata["local_entry_policy"], "validated")
            self.assertEqual(metadata["protection_scope"], "candidate_retest_low")
            self.assertEqual(metadata["signal_origin_date"], "2025-08-29")
            self.assertEqual(metadata["signal_confirmed_at"], "2025-09-01")
            self.assertEqual(metadata["local_expires_at"], "2025-09-03T15:05:00")
            self.assertEqual(metadata["local_buy_ttl_sessions"], 2)
            quote.price = 9
            touched = panel._candidate("sh600000", now, {})
            self.assertFalse(touched["eligible"])
            self.assertIn("当前报价", touched["reason"])
            quote.price = 10
            rows[1]["low"] = 8.8
            recovered = panel._candidate("sh600000", now, {})
            self.assertFalse(recovered["eligible"])
            self.assertIn("2025-09-02", recovered["reason"])
            self.assertIn("原买点已失效", recovered["reason"])
        self.assertEqual(host.account, before)


if __name__ == "__main__":
    unittest.main()
