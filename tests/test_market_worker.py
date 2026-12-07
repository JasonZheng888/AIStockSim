"""Offline asynchronous market transport and full watch payload regressions."""
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

from PySide6.QtCore import QObject, QThread, Slot
from PySide6.QtWidgets import QApplication

from trading_core.market_worker import MarketDataCoordinator
from trading_core.watch_quotes import fetch_watch_rows


class Receiver(QObject):
    def __init__(self):
        super().__init__()
        self.results = []
        self.threads = []

    @Slot(object)
    def receive(self, payload):
        self.results.append(payload)
        self.threads.append(QThread.currentThread())


class FakeProvider:
    def __init__(self, calls, *, gate=None, fail_daily=None):
        self.calls = calls
        self.gate = gate
        self.fail_daily = set(fail_daily or [])
        self.session = SimpleNamespace(close=lambda: calls.append(("close", threading.get_ident())))
        calls.append(("factory", threading.get_ident()))

    def fetch(self, codes):
        self.calls.append(("quotes", list(codes), threading.get_ident()))
        if self.gate is not None:
            self.gate.wait(2)
        return {code: {"price": 10} for code in codes}

    def fetch_daily_klines(self, codes):
        self.calls.append(("daily", list(codes), threading.get_ident()))
        if codes[0] in self.fail_daily:
            raise ValueError("fixture daily failure")
        return {code: [{"date": "2026-09-30", "close": 10}] for code in codes}

    def fetch_money_flows(self, codes):
        self.calls.append(("flows", list(codes), threading.get_ident()))
        return {code: {"main_net": 1} for code in codes}

    def fetch_intraday_points(self, codes):
        self.calls.append(("intraday", list(codes), threading.get_ident()))
        return {code: [{"time": "10:00", "price": 10}] for code in codes}


class CoordinatorTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication(["market-worker-tests"])

    def setUp(self):
        self.services = []
        self.gates = []

    def pump(self, predicate, timeout=3):
        end = time.monotonic() + timeout
        while not predicate():
            self.app.processEvents()
            if time.monotonic() > end:
                self.fail("Timed out waiting for worker fixture")
            time.sleep(.002)
        self.app.processEvents()

    def tearDown(self):
        for gate in self.gates:
            gate.set()
        for service in self.services:
            service.shutdown()
        self.pump(lambda: all(not item.is_running for item in self.services))

    def create(self, factory, **kwargs):
        service = MarketDataCoordinator(factory, **kwargs)
        receiver = Receiver()
        service.result_ready.connect(receiver.receive)
        self.services.append(service)
        return service, receiver

    def test_network_factory_runs_off_gui_and_results_return_to_gui_quotes_first(self):
        calls = []
        def watch(codes, **kwargs):
            calls.append(("watch", list(codes), threading.get_ident()))
            return [[codes[0]] + ["fixture"] * 12], [{"delta": 1}]
        service, receiver = self.create(lambda: FakeProvider(calls), watch_fetcher=watch)
        request_id = service.request(["sh600000"], watch_request={"codes": ["sh600000"], "b1s1_display": "both"})
        self.pump(lambda: not service.busy)
        phases = [item["phase"] for item in receiver.results]
        self.assertEqual(phases[:2], ["quotes", "watch"])
        self.assertEqual(phases[-1], "complete")
        self.assertTrue(all(item["request_id"] == request_id for item in receiver.results))
        self.assertTrue(all(thread == self.app.thread() for thread in receiver.threads))
        self.assertTrue(all(call[-1] != threading.get_ident() for call in calls))
        self.assertEqual(len(next(item for item in receiver.results if item["phase"] == "watch")["watch_rows"][0]), 13)

    def test_request_returns_without_waiting_and_busy_requests_coalesce(self):
        calls, gate = [], threading.Event()
        self.gates.append(gate)
        service, receiver = self.create(lambda: FakeProvider(calls, gate=gate))
        started = time.monotonic()
        service.request(["sh600000"], include_history=False)
        self.assertLess(time.monotonic() - started, .2)
        self.pump(lambda: any(item[0] == "quotes" for item in calls))
        service.request(["sh600001"], include_history=False)
        latest = service.request(["sh600002"], include_history=False)
        gate.set()
        self.pump(lambda: not service.busy)
        quote_calls = [item for item in calls if item[0] == "quotes"]
        self.assertEqual(len(quote_calls), 2)
        self.assertEqual(quote_calls[-1][1], ["sh600000", "sh600001", "sh600002"])
        self.assertEqual(sum(item[0] == "factory" for item in calls), 1)
        self.assertEqual(receiver.results[-1]["request_id"], latest)

    def test_history_rotates_and_failure_does_not_starve_later_symbols(self):
        calls, now = [], [0.0]
        codes = ["sh600000", "sh600001", "sh600002"]
        service, receiver = self.create(lambda: FakeProvider(calls, fail_daily=[codes[0]]), history_batch_size=1, clock=lambda: now[0])
        for _ in range(3):
            service.request(codes, flow_codes=[], intraday_codes=[])
            self.pump(lambda: not service.busy)
        self.assertEqual([item[1][0] for item in calls if item[0] == "daily"], codes)
        service.request(codes, flow_codes=[], intraday_codes=[])
        self.pump(lambda: not service.busy)
        self.assertEqual(sum(item[0] == "daily" for item in calls), 3)
        now[0] = 61
        service.request(codes, flow_codes=[], intraday_codes=[])
        self.pump(lambda: not service.busy)
        self.assertEqual([item[1][0] for item in calls if item[0] == "daily"][-1], codes[0])
        self.assertTrue(any(item["errors"] for item in receiver.results))

    def test_complete_receiver_can_submit_another_request_without_false_idle(self):
        calls, idle_states = [], []
        service, receiver = self.create(lambda: FakeProvider(calls))
        def followup(payload):
            if payload["phase"] == "complete" and payload["request_id"] == 1:
                service.request(["sh600001"], include_history=False)
        service.result_ready.connect(followup)
        service.idle.connect(lambda: idle_states.append(service.busy))
        service.request(["sh600000"], include_history=False)
        self.pump(lambda: any(item["phase"] == "complete" and item["request_id"] == 2 for item in receiver.results))
        self.assertEqual(idle_states, [False])
        self.assertEqual(sum(item[0] == "quotes" for item in calls), 2)

    def test_pending_watch_uses_latest_detached_options(self):
        calls, gate = [], threading.Event()
        self.gates.append(gate)
        def watch(codes, **kwargs):
            calls.append(("watch_options", list(codes), kwargs["name_length"]))
            return [], []
        service, receiver = self.create(lambda: FakeProvider(calls, gate=gate), watch_fetcher=watch)
        service.request(["sh600000"], include_history=False)
        self.pump(lambda: any(item[0] == "quotes" for item in calls))
        options = {"codes": ["sh600000"], "name_length": 2}
        service.request(["sh600000"], include_history=False, watch_request=options)
        options["name_length"] = 9
        options["codes"].append("sh600001")
        gate.set()
        self.pump(lambda: not service.busy)
        self.assertEqual([item for item in calls if item[0] == "watch_options"], [("watch_options", ["sh600000"], 2)])

    def test_quote_only_request_does_not_leak_history_categories_into_merged_job(self):
        calls, gate = [], threading.Event()
        self.gates.append(gate)
        service, receiver = self.create(lambda: FakeProvider(calls, gate=gate))
        service.request(["sh600000"], include_history=False)
        self.pump(lambda: any(item[0] == "quotes" for item in calls))
        service.request(["sh600001"], daily_codes=["sh600001"], flow_codes=[], intraday_codes=[])
        gate.set()
        self.pump(lambda: not service.busy)
        self.assertEqual([item[1] for item in calls if item[0] == "daily"], [["sh600001"]])
        self.assertFalse(any(item[0] in ("flows", "intraday") for item in calls))

    def test_watch_failure_is_distinct_from_successful_empty_subscription(self):
        calls = []
        def broken_watch(*args, **kwargs):
            raise ValueError("offline fixture")
        service, receiver = self.create(lambda: FakeProvider(calls), watch_fetcher=broken_watch)
        service.request(["sh600000"], include_history=False, watch_request={"codes": ["sh600000"]})
        self.pump(lambda: not service.busy)
        failure = next(item for item in receiver.results if item["phase"] == "watch")
        self.assertFalse(failure["watch_valid"])
        self.assertTrue(failure["errors"])
        receiver.results.clear()
        service.request([], include_history=False, watch_request={"codes": []})
        self.pump(lambda: not service.busy)
        empty = next(item for item in receiver.results if item["phase"] == "watch")
        self.assertTrue(empty["watch_valid"])
        self.assertEqual(empty["watch_rows"], [])
        self.assertEqual(empty["errors"], [])

    def test_intraday_success_retries_after_twenty_seconds_not_failure_backoff(self):
        calls, now = [], [0.0]
        service, receiver = self.create(lambda: FakeProvider(calls), clock=lambda: now[0])
        for stamp in (0, 19, 20):
            now[0] = stamp
            service.request(["sh600000"], daily_codes=[], flow_codes=[])
            self.pump(lambda: not service.busy)
        self.assertEqual(sum(item[0] == "intraday" for item in calls), 2)

    def test_twenty_one_symbols_rotate_past_failed_first_symbol_then_force_all(self):
        calls, now = [], [0.0]
        codes = [f"sh60{index:04d}" for index in range(21)]
        service, receiver = self.create(lambda: FakeProvider(calls, fail_daily=[codes[0]]), clock=lambda: now[0])
        for _ in range(6):
            service.request(codes, flow_codes=[], intraday_codes=[])
            self.pump(lambda: not service.busy)
        fetched = [item[1][0] for item in calls if item[0] == "daily"]
        self.assertEqual(fetched, codes)
        self.assertEqual(fetched.count(codes[0]), 1)
        failures = [error for result in receiver.results for error in result["errors"]]
        self.assertEqual([item["code"] for item in failures], [codes[0]])
        calls.clear()
        forced = service.request(codes, force=True, flow_codes=[], intraday_codes=[])
        self.pump(lambda: not service.busy)
        self.assertEqual(set(item[1][0] for item in calls if item[0] == "daily"), set(codes))
        self.assertEqual(sum(item[0] == "daily" for item in calls), 21)
        phases = [item["phase"] for item in receiver.results if item["request_id"] == forced]
        self.assertEqual(phases[0], "quotes")
        self.assertEqual(phases[-1], "complete")

    def test_same_day_daily_cache_refetches_after_thirty_minutes(self):
        calls, now = [], [0.0]
        service, receiver = self.create(lambda: FakeProvider(calls), clock=lambda: now[0])
        for stamp in (0, 1799, 1800):
            now[0] = stamp
            service.request(["sh600000"], flow_codes=[], intraday_codes=[])
            self.pump(lambda: not service.busy)
        self.assertEqual(sum(item[0] == "daily" for item in calls), 2)

    def test_bar_sink_runs_in_worker_and_commits_before_bars_are_emitted(self):
        calls, committed = [], []
        def persist(code, bars):
            committed.append((code, list(bars), threading.get_ident()))
        service, receiver = self.create(lambda: FakeProvider(calls), bar_sink=persist)
        observed = []
        service.result_ready.connect(lambda payload: observed.append(bool(committed)) if payload["bars"] else None)
        service.request(["sh600000"], flow_codes=[], intraday_codes=[])
        self.pump(lambda: not service.busy)
        result = next(item for item in receiver.results if item["bars"])
        self.assertTrue(result["bar_persisted"])
        self.assertEqual(committed[0][0], "sh600000")
        self.assertNotEqual(committed[0][2], threading.get_ident())
        self.assertEqual(observed, [True])

    def test_failed_bar_sink_does_not_publish_bars_or_start_success_ttl(self):
        calls, now, failed = [], [0.0], [True]
        def persist(code, bars):
            if failed[0]:
                raise OSError("fixture storage busy")
        service, receiver = self.create(lambda: FakeProvider(calls), bar_sink=persist, clock=lambda: now[0])
        service.request(["sh600000"], flow_codes=[], intraday_codes=[])
        self.pump(lambda: not service.busy)
        self.assertFalse(any(item["bars"] for item in receiver.results))
        self.assertTrue(any("storage busy" in error["message"] for item in receiver.results for error in item["errors"]))
        failed[0], now[0] = False, 59
        service.request(["sh600000"], flow_codes=[], intraday_codes=[])
        self.pump(lambda: not service.busy)
        self.assertEqual(sum(item[0] == "daily" for item in calls), 1)
        now[0] = 61
        service.request(["sh600000"], flow_codes=[], intraday_codes=[])
        self.pump(lambda: not service.busy)
        self.assertEqual(sum(item[0] == "daily" for item in calls), 2)
        self.assertTrue(any(item["bars"] and item["bar_persisted"] for item in receiver.results))

    def test_force_many_symbols_delivers_quotes_while_first_history_call_is_waiting(self):
        calls, gate = [], threading.Event()
        self.gates.append(gate)
        codes = [f"sh60{index:04d}" for index in range(21)]
        class SlowHistory(FakeProvider):
            def fetch_daily_klines(self, batch):
                if batch[0] == codes[0]:
                    self.calls.append(("history_wait", threading.get_ident()))
                    gate.wait(2)
                return super().fetch_daily_klines(batch)
        service, receiver = self.create(lambda: SlowHistory(calls))
        service.request(codes, force=True, flow_codes=[], intraday_codes=[])
        self.pump(lambda: any(item["phase"] == "quotes" for item in receiver.results))
        self.assertTrue(service.busy)
        self.assertFalse(any(item["phase"] == "history" for item in receiver.results))
        gate.set()
        self.pump(lambda: not service.busy)
        self.assertEqual(sum(item[0] == "daily" for item in calls), 21)

    def test_shutdown_during_network_wait_is_nonblocking_and_drops_pending(self):
        calls, gate = [], threading.Event()
        self.gates.append(gate)
        service, receiver = self.create(lambda: FakeProvider(calls, gate=gate))
        service.request(["sh600000"])
        self.pump(lambda: any(item[0] == "quotes" for item in calls))
        service.request(["sh600001"])
        start = time.monotonic()
        service.shutdown()
        self.assertLess(time.monotonic() - start, .2)
        self.assertIsNone(service.request(["sh600002"]))
        gate.set()
        self.pump(lambda: not service.is_running)
        self.assertEqual(sum(item[0] == "quotes" for item in calls), 1)
        self.assertFalse(any(item[0] == "daily" for item in calls))
        self.assertEqual(sum(item[0] == "close" for item in calls), 1)
        self.assertTrue(all(item["phase"] != "history" for item in receiver.results))

    def test_new_request_preempts_history_between_symbols_without_overlapping_calls(self):
        calls, gate = [], threading.Event()
        self.gates.append(gate)
        class SlowHistory(FakeProvider):
            def fetch_daily_klines(self, codes):
                result = super().fetch_daily_klines(codes)
                if codes[0] == "sh600000":
                    gate.wait(2)
                return result
        service, receiver = self.create(lambda: SlowHistory(calls))
        codes = ["sh600000", "sh600001", "sh600002"]
        service.request(codes, flow_codes=[], intraday_codes=[])
        self.pump(lambda: any(item[0] == "daily" for item in calls))
        service.request(codes, flow_codes=[], intraday_codes=[])
        gate.set()
        self.pump(lambda: not service.busy)
        phases = [item[0] for item in calls if item[0] in ("quotes", "daily")]
        self.assertEqual(phases, ["quotes", "daily", "quotes", "daily", "daily"])


def sina_line(code="sh600000", auction=False):
    fields = ["测试银行", "10", "9", "10", "11", "8", "10", "10" if auction else "10.1", "10000", "100000"]
    for _ in range(5):
        fields.extend(["1000", "10"])
    for _ in range(5):
        fields.extend(["500", "10" if auction else "10.1"])
    fields.extend(["2026-10-08", "10:00:00", "00"])
    return f'var hq_str_{code}="' + ",".join(fields) + '";'


class WatchAdapterTests(unittest.TestCase):
    def session(self, text="", payload=None):
        return SimpleNamespace(get=lambda *args, **kwargs: SimpleNamespace(text=text, json=lambda: payload or {}))

    def test_complete_cn_fields_both_book_labels_and_candle_remain(self):
        rows, signs = fetch_watch_rows(["sh600000"], short_code=True, name_length=2, b1s1_display="both",
                                      session=self.session(sina_line()))
        self.assertEqual(len(rows[0]), 13)
        self.assertEqual(rows[0][:2], ["600000", "测试"])
        self.assertEqual(rows[0][5], "10(10.00)<")
        self.assertEqual(rows[0][6], " 5(10.10)")
        self.assertEqual(rows[0][12]["k"], (10, 10, 11, 8, 9))
        self.assertEqual(signs[0]["b1"], 1)
        self.assertEqual(signs[0]["s1"], -1)

    def test_auction_and_etf_precision_preserved(self):
        rows, signs = fetch_watch_rows(["sh510300"], b1s1_display="both", session=self.session(sina_line("sh510300", True)))
        self.assertEqual(rows[0][5], "5(10.000)")
        self.assertEqual(rows[0][6], "-5(10.000)")
        self.assertEqual(signs[0]["b1"], -1)
        self.assertEqual(signs[0]["s1"], -1)

    def test_hk_complete_payload_and_fallback(self):
        payload = {"data": {"diff": [{"f12": "01810", "f14": "小米集团", "f2": 30, "f3": 2, "f4": 1,
                    "f5": 1000, "f6": 30000, "f15": 31, "f16": 29, "f17": 29, "f18": 29, "f31": 30, "f33": 30.1}]}}
        rows, signs = fetch_watch_rows(["hk01810"], session=self.session(payload=payload))
        self.assertEqual(len(rows[0]), 13)
        self.assertEqual(rows[0][0], "hk01810")
        self.assertEqual(rows[0][5:7], ["30.000", "30.100"])
        fields = ["Xiaomi", "小米集团", "29", "29", "31", "28", "30", "1", "3.448", "30", "30.1", "30000", "1000", "0", "0", "0", "0", "2026/10/08", "10:00:00"]
        rows, signs = fetch_watch_rows(["hk01810"], session=self.session('var hq_str_rt_hk01810="' + ",".join(fields) + '";'))
        self.assertEqual(rows[0][11], "10:00:00")
        self.assertEqual(rows[0][12]["k"], (29, 30, 31, 28, 29))

    def test_requested_order_and_duplicate_removal_preserved(self):
        text = sina_line("sh600000") + "\n" + sina_line("sh600001")
        rows, _ = fetch_watch_rows(["sh600001", "sh600000", "sh600001"], session=self.session(text))
        self.assertEqual([row[0] for row in rows], ["sh600001", "sh600000"])


class EmptyWatchSubscriptionTests(unittest.TestCase):
    def test_transient_error_preserves_existing_candle_delegate(self):
        from StockWidget import FloatLabel
        widget = SimpleNamespace(k_column_visible_index=12, table=SimpleNamespace(setItemDelegateForColumn=Mock()),
                                 error_label=SimpleNamespace(setText=Mock(), setVisible=Mock()), _defer_fit=Mock())
        FloatLabel._show_error(widget, "离线，保留旧帧")
        self.assertEqual(widget.k_column_visible_index, 12)
        widget.table.setItemDelegateForColumn.assert_not_called()
        widget.error_label.setVisible.assert_called_once_with(True)

    def test_clearing_all_checked_codes_stays_empty_instead_of_subscribing_an_index(self):
        from StockWidget import FloatLabel
        widget = SimpleNamespace(checked_codes=["sh600000"], _notify_change=Mock(), _refresh_from_function=Mock())
        FloatLabel.set_checked_codes(widget, [])
        self.assertEqual(widget.checked_codes, [])
        widget._notify_change.assert_called_once()
        widget._refresh_from_function.assert_called_once()

    def test_empty_legacy_watch_clears_old_rows_without_network(self):
        from StockWidget import FloatLabel
        widget = SimpleNamespace(checked_codes=[], _clear_error=Mock(), _project_columns=Mock(), _get_price=Mock())
        FloatLabel._refresh_from_function(widget)
        widget._clear_error.assert_called_once()
        widget._project_columns.assert_called_once_with([], [])
        widget._get_price.assert_not_called()


class MainWindowWatchDeliveryTests(unittest.TestCase):
    def host(self, codes=None):
        options = {"codes": ["sh600000"] if codes is None else codes,
                   "short_code": False, "name_length": 0, "b1s1_display": "qty"}
        window = SimpleNamespace(_clear_error=Mock(), _show_error=Mock(), _project_columns=Mock())
        host = SimpleNamespace(_closing=False, money_flow_cache={}, intraday_cache={},
                               _watch_rows=[["old frame"]], _watch_sign=[{"delta": 1}],
                               compact_window=window, watch_request=lambda: options,
                               schedule_current_page_render=Mock(), write_codex_snapshot=Mock())
        return host, options

    def deliver(self, host, **payload):
        from StockTradingSim import MainWindow
        MainWindow._market_result(host, {"quotes": {}, "flows": {}, "bars": {}, "intraday": {},
                                        "watch_rows": [], "watch_sign": [], "errors": [], **payload})

    def test_other_phase_or_old_display_options_never_replace_watch_frame(self):
        host, options = self.host()
        self.deliver(host, phase="history", watch_request=options)
        self.deliver(host, phase="watch", watch_valid=True, watch_request={**options, "name_length": 2})
        self.assertEqual(host._watch_rows, [["old frame"]])
        host.compact_window._project_columns.assert_not_called()

    def test_failed_watch_keeps_frame_and_shows_error(self):
        host, options = self.host()
        self.deliver(host, phase="watch", watch_valid=False, watch_request=options,
                     errors=[{"stage": "watch", "message": "offline"}])
        self.assertEqual(host._watch_rows, [["old frame"]])
        host.compact_window._show_error.assert_called_once()
        host.compact_window._project_columns.assert_not_called()
        host.compact_window._clear_error.assert_not_called()

    def test_successful_empty_subscription_clears_last_frame(self):
        host, options = self.host(codes=[])
        self.deliver(host, phase="watch", watch_valid=True, watch_request=options)
        self.assertEqual(host._watch_rows, [])
        host.compact_window._project_columns.assert_called_once_with([], [])


if __name__ == "__main__":
    unittest.main()
