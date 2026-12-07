"""Real MainWindow integration, synthetic accounts/providers, no network access."""
from copy import deepcopy
import datetime as dt
import json
from pathlib import Path
import tempfile
import threading
import time
import traceback
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication

import StockTradingSim as sim
import trading_core.market_worker as market_module


class FixtureControl:
    def __init__(self):
        self.quote_gate = threading.Event()
        self.quote_gate.set()
        self.history_gate = threading.Event()
        self.history_gate.set()
        self.quote_started = threading.Event()
        self.history_started = threading.Event()
        self.watch_failed = False
        self.calls = []

    def provider(self):
        control = self
        class Provider:
            def __init__(self):
                self.session = SimpleNamespace(close=Mock())

            def fetch(self, codes):
                control.calls.append(("quotes", threading.get_ident()))
                control.quote_started.set()
                if not control.quote_gate.wait(2):
                    raise TimeoutError("fixture quote gate")
                now = dt.datetime.now()
                return {code: sim.Quote(code, "合成证券", 10, 1, 11.11, now.strftime("%H:%M:%S"),
                                       "offline integration", "HKD" if code.startswith("hk") else "CNY", now.date().isoformat())
                        for code in codes}

            def fetch_daily_klines(self, codes):
                control.calls.append(("history", threading.get_ident()))
                control.history_started.set()
                if not control.history_gate.wait(2):
                    raise TimeoutError("fixture history gate")
                return {code: [sim.DailyKLine(code, "2026-09-29", 10, 10, 11, 9, 1000, 10000, 0, 0, 0, 0, "offline integration"),
                               sim.DailyKLine(code, "2026-09-30", 10, 10, 11, 9, 1000, 10000, 0, 0, 0, 0, "offline integration")]
                        for code in codes}

            def fetch_money_flows(self, codes):
                return {}

            def fetch_intraday_points(self, codes):
                return {}
        return Provider()

    def watch(self, codes, *, short_code=False, name_length=0, b1s1_display="qty", **kwargs):
        self.calls.append(("watch", threading.get_ident()))
        if self.watch_failed:
            raise OSError("fixture watch disconnected")
        rows, signs = [], []
        for code in codes:
            name = "合成证券"
            rows.append([code[2:] if short_code else code, name[:name_length] if name_length else name,
                         "10.00 ", "+1.00", "+11.11%", "10(10.00)<", " 5(10.10)", "+33.33%",
                         "1.00万", "10.00万", "10.00", "10:00:00", {"k": (9, 10, 11, 8, 9)}])
            signs.append({"delta": 1, "commi": 1, "avg": 1, "b1": 1, "s1": -1})
        return rows, signs


class V4WorkspaceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication(["v4-isolated-workspace-tests"])
        cls.app.setQuitOnLastWindowClosed(False)

    def setUp(self):
        self.project = Path(__file__).resolve().parents[1]
        self.build = (self.project / "build").resolve()
        self.build.mkdir(exist_ok=True)
        self.temp = tempfile.TemporaryDirectory(prefix="v4-integration-", dir=self.build)
        self.account = Path(self.temp.name).resolve()
        assert self.account.parent == self.build
        self.control = FixtureControl()
        self.window = None
        self.patches = []
        self.qt_errors = []
        self._patch(patch("sys.excepthook", side_effect=lambda kind, value, tb:
                         self.qt_errors.append("".join(traceback.format_exception(kind, value, tb)))))
        filenames = {
            "CONFIG_FILE": "portfolio.json", "CODEX_ORDER_FILE": "codex_orders.json",
            "CODEX_SNAPSHOT_FILE": "codex_snapshot.json", "CODEX_RESULT_FILE": "codex_result.json",
            "CODEX_KLINE_FILE": "codex_kline_history.json", "TRADING_CALENDAR_FILE": "trading_calendar.json",
            "COMPACT_CONFIG_FILE": "compact_config.json",
        }
        self._patch(patch.object(sim, "CONFIG_DIR", str(self.account)))
        for name, filename in filenames.items():
            self._patch(patch.object(sim, name, str(self.account / filename)))
        self._patch(patch.object(sim.LegacyStockWidget, "CONFIG_DIR", str(self.account / "watch")))
        self._patch(patch.object(sim.LegacyStockWidget, "CONFIG_FILE", str(self.account / "watch" / "SW_config.json")))
        self._patch(patch.object(sim.LegacyStockWidget.FloatLabel, "_register_hotkey"))
        self.network = self._patch(patch("requests.sessions.Session.request", side_effect=AssertionError("Network forbidden in integration test")))
        self._patch(patch.object(sim, "QuoteService", self.control.provider))
        self._patch(patch.object(market_module, "fetch_watch_rows", self.control.watch))
        self._patch(patch.object(sim, "trading_time_error", return_value=None))
        self.app_exit = self._patch(patch.object(QApplication, "exit"))
        defaults = sim.PortfolioStore.__new__(sim.PortfolioStore)._default()
        defaults.update(version="3.3.0", cash=123456.78, initial_cash=200000,
                        watchlist=["sh600000", "hk01810"], refresh_seconds=60)
        defaults["lots"] = [{"id": "synthetic-old-lot", "code": "sh600000", "name": "合成旧持仓", "qty": 100,
                             "buy_date": "2026-09-01", "buy_time": "2026-09-01 10:00:00", "buy_price": 9,
                             "local_signal_id": "sh600000:old-entry", "structure_stop": 8, "stop_triggered": False}]
        defaults["pending_orders"] = [{"id": "synthetic-old-order", "code": "sh600000", "name": "合成委托", "action": "BUY",
                                       "qty": 100, "limit_price": 1, "status": "ACTIVE", "operator": "本地策略",
                                       "local_signal_id": "sh600000:old-signal", "signal_confirmed_at": "2026-09-01",
                                       "local_auto_event_id": "second_third:sh600000:old-signal", "structure_stop": .5}]
        defaults["strategy_settings"].update(local_mode="second_third", local_auto_submit=False,
            local_auto_events={"second_third:sh600000:old-signal": "2026-09-02T10:00:00"})
        self.before = deepcopy(defaults)
        Path(sim.CONFIG_FILE).write_text(json.dumps(defaults, ensure_ascii=False), encoding="utf-8")
        headers = ["代码", "名称", "现价", "涨跌值", "涨跌幅", "买一", "卖一", "委比", "成交量", "成交额", "均价", "时间", "K线"]
        Path(sim.COMPACT_CONFIG_FILE).write_text(json.dumps({"codes": defaults["watchlist"], "checked_codes": defaults["watchlist"],
            "flags": {header: True for header in headers}, "short_code": True, "name_length": 2, "b1s1_display": "both",
            "font_size": 12, "opacity_pct": 73, "header_visible": True, "hotkey": "Ctrl+Alt+F"}, ensure_ascii=False), encoding="utf-8")
        real_single_shot = QTimer.singleShot
        def startup_filter(milliseconds, callback):
            if milliseconds not in (700, 1800, 12000):
                real_single_shot(milliseconds, callback)
        with patch.object(QTimer, "singleShot", side_effect=startup_filter):
            self.window = sim.MainWindow()
        self.window.timer.stop()
        self.window.codex_timer.stop()

    def _patch(self, patcher):
        result = patcher.start()
        self.patches.append(patcher)
        return result

    def pump(self, predicate, timeout=3):
        deadline = time.monotonic() + timeout
        while not predicate():
            self.app.processEvents()
            if time.monotonic() >= deadline:
                self.fail("Timed out waiting for isolated MainWindow")
            time.sleep(.002)
        self.app.processEvents()

    def tearDown(self):
        self.control.quote_gate.set()
        self.control.history_gate.set()
        try:
            if self.window is not None:
                self.window._closing = True
                self.window.timer.stop()
                self.window.codex_timer.stop()
                if hasattr(self.window, "_watch_request_timer"):
                    self.window._watch_request_timer.stop()
                self.window.shutdown_compact()
                self.window.market_worker.shutdown()
                self.window.shutdown_ai_workspace()
                self.window.data_manager.tasks.shutdown()
                self.pump(lambda: not self.window.market_worker.is_running and not self.window.ai_tasks.is_running
                                  and not self.window.data_manager.tasks.is_running)
                self.window.trading_engine.close()
                self.window.tray.hide()
                for slot in (self.window.save_main_window_state, self.window.shutdown_compact, self.window.shutdown_background):
                    try:
                        self.app.aboutToQuit.disconnect(slot)
                    except (RuntimeError, TypeError):
                        pass
                self.window.hide()
                self.window.deleteLater()
                self.app.processEvents()
            self.network.assert_not_called()
            self.assertEqual(self.qt_errors, [], "Unhandled Qt slot exception(s):\n" + "\n".join(self.qt_errors))
        finally:
            for patcher in reversed(self.patches):
                patcher.stop()
            # All worker connections are closed before removing this test-owned directory.
            assert self.account.parent == self.build
            self.temp.cleanup()

    def test_legacy_ledger_survives_and_quotes_arrive_before_slow_history_with_live_heartbeat(self):
        window = self.window
        for key in ("cash", "lots", "pending_orders"):
            self.assertEqual(window.store.data[key], self.before[key])
        self.assertEqual(window.store.strategy_config()["local_auto_events"], self.before["strategy_settings"]["local_auto_events"])
        self.assertEqual(window.local_strategy_panel.mode.currentData(), "second_third")
        backup = self.account / "backups" / "pre-v4" / "portfolio.json"
        self.assertEqual(json.loads(backup.read_text(encoding="utf-8"))["pending_orders"], self.before["pending_orders"])
        beats = []
        timer = QTimer(window)
        timer.setInterval(5)
        timer.timeout.connect(lambda: beats.append(time.monotonic()))
        timer.start()
        self.control.history_gate.clear()
        started = time.monotonic()
        window.refresh_quotes(auto=False)
        self.assertLess(time.monotonic() - started, .2)
        self.pump(lambda: "sh600000" in window.quote_cache and self.control.history_started.is_set() and len(beats) >= 3)
        self.assertTrue(window.market_worker.busy)
        self.assertNotIn("sh600000", window.daily_kline_cache)
        self.assertEqual(window.store.cash, self.before["cash"])
        self.assertEqual([{key: value for key, value in lot.items() if key != "lot_id"}
                          for lot in window.store.data["lots"]], self.before["lots"])
        self.assertTrue(all(lot.get("lot_id") for lot in window.store.data["lots"]))
        self.assertEqual(window.store.data["pending_orders"][0]["local_auto_event_id"], self.before["pending_orders"][0]["local_auto_event_id"])
        self.control.history_gate.set()
        self.pump(lambda: not window.market_worker.busy)
        timer.stop()
        self.assertEqual(len(window.daily_kline_cache["sh600000"]), 2)
        self.assertEqual(len(window.market_database.load_bars("sh600000")), 2)
        self.assertTrue(all(thread != threading.get_ident() for _, thread in self.control.calls))

    def test_shared_watch_round_trip_keeps_fields_settings_and_last_frame_on_failure(self):
        window = self.window
        window.show()
        window.enter_compact_mode()
        watch = window.compact_window
        watch.timer.stop()
        watch._keep_top_timer.stop()
        self.pump(lambda: bool(window._watch_rows) and not window.market_worker.busy)
        self.assertTrue(watch.isVisible())
        self.assertFalse(window.isVisible())
        self.assertEqual(len(window._watch_rows[0]), 13)
        self.assertEqual(watch.model.columnCount(), 13)
        self.assertEqual(window._watch_rows[0][:2], ["600000", "合成"])
        self.assertEqual(window._watch_rows[0][5:7], ["10(10.00)<", " 5(10.10)"])
        self.assertIn("k", window._watch_rows[0][12])
        before_settings = (watch.font.pointSize(), watch.opacity_pct, watch.b1s1_display, watch.short_code, watch.name_length)
        frame = deepcopy(window._watch_rows)
        self.control.watch_failed = True
        window.request_watch_quotes()
        self.pump(lambda: watch.error_label.isVisible())
        self.assertEqual(window._watch_rows, frame)
        self.assertIsNotNone(watch.k_column_visible_index)
        window.exit_compact_mode()
        self.assertTrue(window.isVisible())
        self.assertFalse(watch.isVisible())
        window.enter_compact_mode()
        watch.timer.stop()
        watch._keep_top_timer.stop()
        self.assertIs(window.compact_window, watch)
        self.assertEqual((watch.font.pointSize(), watch.opacity_pct, watch.b1s1_display, watch.short_code, watch.name_length), before_settings)
        self.control.watch_failed = False
        watch.set_checked_codes([])
        self.pump(lambda: window._watch_rows == [])
        self.assertEqual(watch.model.rowCount(), 0)

    def test_close_stops_timers_and_ignores_late_quote_that_would_fill_an_order(self):
        window = self.window
        window.store.data["pending_orders"][0]["limit_price"] = 99
        self.control.quote_gate.clear()
        window.refresh_quotes(auto=False)
        self.pump(self.control.quote_started.is_set)
        baseline = deepcopy(window.store.data)
        window.timer.start(5)
        window.codex_timer.start(5)
        with patch.object(window, "try_execute_pending_orders", wraps=window.try_execute_pending_orders) as matching:
            window.quit_app()
            self.assertTrue(window._closing)
            self.assertFalse(window.timer.isActive())
            self.assertFalse(window.codex_timer.isActive())
            self.assertTrue(window.market_worker.is_running)
            self.control.quote_gate.set()
            self.pump(lambda: not window.market_worker.is_running and self.app_exit.called)
            matching.assert_not_called()
        for key in ("cash", "lots", "pending_orders", "trades"):
            self.assertEqual(window.store.data[key], baseline[key])
        self.assertEqual(window.quote_cache, {})


if __name__ == "__main__":
    unittest.main()
