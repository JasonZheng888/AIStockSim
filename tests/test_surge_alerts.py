"""Regressions for completed-minute, arrival-time, and separate reference data."""
from datetime import timedelta
from threading import Event, get_ident
import time
import unittest

from PySide6.QtWidgets import QApplication

from minute_history import local_asof
from trading_core.surge_alerts import (
    SurgeAlert, SurgeMinute, evaluate_surge, parse_sina_minutes, parse_tencent_minutes,
    required_window, target_minute, with_benchmark,
)
from trading_core.surge_worker import SurgeAlertCoordinator


CN = "sh688820"
HK = "hk01810"
END = local_asof("2026-11-27T10:15:00")


def minute_fixture(code=CN, end=END, price=102.0, turnover=300.0):
    clock = required_window(code, end)
    samples = [500, 100, 99, 100, 400]
    return [SurgeMinute(stamp, 100.0, amount) for stamp, amount in zip(clock[:-1], samples)] + [
        SurgeMinute(clock[-1], price, turnover)
    ]


class CompletedMinuteTests(unittest.TestCase):
    def test_thresholds_use_exact_previous_close_and_exclude_current_from_median(self):
        complete, event = evaluate_surge(CN, END, minute_fixture())
        self.assertTrue(complete)
        self.assertEqual(event.timestamp, END)
        self.assertAlmostEqual(event.gain_pct, 2.0)
        self.assertEqual(event.turnover_multiple, 3.0)
        self.assertEqual(SurgeAlert.from_dict(event.to_dict()), event)
        self.assertEqual(evaluate_surge(CN, END, minute_fixture(price=101.99)), (True, None))
        self.assertEqual(evaluate_surge(CN, END, minute_fixture(turnover=299.9)), (True, None))

    def test_lunch_uses_last_actual_morning_minute_for_each_market(self):
        end = local_asof("2026-11-27T13:01:00")
        for code, closing in ((CN, "11:30"), (HK, "12:00")):
            with self.subTest(code=code):
                bars = minute_fixture(code, end)
                self.assertEqual(bars[-2].timestamp.strftime("%H:%M"), closing)
                synthetic_lunch = SurgeMinute(end - timedelta(minutes=1), 500.0, 900.0)
                self.assertIsNotNone(evaluate_surge(code, end, bars + [synthetic_lunch])[1])
        self.assertIsNone(target_minute(CN, end - timedelta(minutes=1)))

    def test_gaps_duplicate_or_stale_points_cannot_create_an_alert(self):
        original = minute_fixture()
        future = SurgeMinute(END + timedelta(minutes=1), 500, 10000)
        self.assertEqual(evaluate_surge(CN, END, original[:-1] + [future]), (False, None))
        self.assertEqual(evaluate_surge(CN, END, original + [original[2]]), (False, None))
        self.assertEqual(evaluate_surge(CN, END, original[1:]), (False, None))
        self.assertIsNone(target_minute(CN, END + timedelta(seconds=2)))
        self.assertEqual(target_minute(CN, END + timedelta(seconds=3)), END)
        self.assertIsNone(target_minute(CN, local_asof("2026-11-27T15:00:10")))

    def test_benchmark_missing_or_falling_keeps_same_signal(self):
        _, event = evaluate_surge(CN, END, minute_fixture())
        self.assertIsNone(with_benchmark(event, "科创50", []).benchmark_gain_pct)
        before = END - timedelta(minutes=1)
        negative = with_benchmark(event, "科创50", [SurgeMinute(before, 100, None), SurgeMinute(END, 98, None)])
        self.assertAlmostEqual(negative.benchmark_gain_pct, -2.0)
        self.assertEqual(negative.gain_pct, event.gain_pct)

    def test_tencent_hk_requires_actual_cumulative_turnover_and_source_timestamp(self):
        lines = ["1155 100 0 1000", "1156 100 0 1100", "1157 100 0 1200", "1158 100 0 1300",
                 "1159 100 0 1400", "1200 100 0 1500", "1300 100 0 1500", "1301 102 0 1800"]
        payload = {"data": {HK: {"data": {"date": "20261127", "data": lines}}}}
        end = local_asof("2026-11-27T13:01:00")
        items = parse_tencent_minutes(payload, HK)
        self.assertEqual(items[-1].turnover, 300)
        self.assertEqual(evaluate_surge(HK, end, items)[1].turnover_multiple, 3)
        del lines[4]
        self.assertEqual(evaluate_surge(HK, end, parse_tencent_minutes(payload, HK)), (False, None))

    def test_sina_does_not_infer_amount_from_volume_times_price(self):
        payload = [{"day": "2026-11-27 10:15:00", "close": "102.000", "amount": "300"},
                   {"day": "2026-11-27 10:14:00", "close": "100.000", "volume": "10"},
                   {"day": "2026-11-27 10:16:01", "close": "110.000", "amount": "700"}]
        valid, missing = parse_sina_minutes(payload)
        self.assertEqual((valid.timestamp, valid.turnover), (END, 300.0))
        self.assertIsNone(missing.turnover)


class SurgeCoordinatorTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication(["surge-alert-tests"])

    def setUp(self):
        self.now = END + timedelta(seconds=4)
        self.services = []
        self.unblock = Event()

    def pump_until(self, predicate):
        latest = time.monotonic() + 4
        while True:
            self.app.processEvents()
            if predicate():
                return
            if time.monotonic() >= latest:
                self.fail("The surge worker did not complete in time")
            time.sleep(.002)

    def create(self, fetcher):
        service = SurgeAlertCoordinator(fetcher=fetcher, clock=lambda: self.now)
        services_closed = []
        service.closed.connect(lambda: services_closed.append(True))
        self.services.append((service, services_closed))
        return service

    def tearDown(self):
        self.unblock.set()
        for service, _ in self.services:
            service.shutdown()
        self.pump_until(lambda: all(closed for _, closed in self.services))

    def test_one_request_per_completed_minute_ignores_indices_and_maintains_cooldown(self):
        calls = []
        received = []
        def fetch(code):
            calls.append((code, get_ident()))
            return minute_fixture() if code == CN else []

        worker = self.create(fetch)
        worker.alert_ready.connect(lambda event: received.append((event, get_ident())))
        self.assertFalse(worker.is_running)
        self.assertEqual(calls, [])
        worker.request([CN, CN, "sh000001", "sz399001"])
        self.pump_until(lambda: len(received) == 1)
        self.pump_until(lambda: worker._batch is None)
        self.assertEqual([code for code, _ in calls], [CN, "sh000688"])
        self.assertTrue(all(tid != get_ident() for _, tid in calls))
        self.assertEqual(received[0][1], get_ident())
        self.assertIsNone(received[0][0].benchmark_gain_pct)
        worker.request([CN])
        self.now += timedelta(minutes=29)
        worker.request([CN])
        self.assertFalse(worker.is_running)
        self.assertEqual(len(calls), 2)

    def test_missing_data_has_one_bounded_retry_and_can_find_the_event(self):
        calls = []
        received = []
        def fetch(code):
            calls.append(code)
            return minute_fixture() if code == CN and calls.count(CN) == 2 else []

        worker = self.create(fetch)
        worker.alert_ready.connect(received.append)
        worker.request([CN])
        self.pump_until(lambda: worker._batch is None)
        self.now += timedelta(seconds=6)
        worker.request([CN])
        self.assertEqual(calls, [CN])
        self.now += timedelta(seconds=3)
        worker.request([CN])
        self.pump_until(lambda: len(received) == 1)
        self.pump_until(lambda: worker._batch is None)
        self.assertEqual(calls, [CN, CN, "sh000688"])

    def test_slow_peer_and_reference_do_not_delay_base_alert(self):
        started = Event()
        received, updates = [], []
        def fetch(code):
            if code == CN:
                return minute_fixture()
            if code == "sh000688":
                started.set()
                self.unblock.wait(2)
                return [SurgeMinute(END - timedelta(minutes=1), 100, None), SurgeMinute(END, 99, None)]
            self.unblock.wait(2)
            return []

        worker = self.create(fetch)
        worker.alert_ready.connect(received.append)
        worker.alert_updated.connect(updates.append)
        worker.request(["sh688110", CN])
        self.pump_until(lambda: started.is_set() and len(received) == 1)
        self.assertEqual(received[0].code, CN)
        self.assertEqual(received[0].benchmark_name, "科创50")
        self.assertIsNone(received[0].benchmark_gain_pct)
        self.assertTrue(worker.is_running)
        self.assertEqual(updates, [])
        self.unblock.set()
        self.pump_until(lambda: len(updates) == 1)
        self.assertEqual(updates[0].timestamp, received[0].timestamp)
        self.assertAlmostEqual(updates[0].benchmark_gain_pct, -1.0)

    def test_shutdown_can_wait_boundedly_and_drops_late_delivery(self):
        started = Event()
        received = []
        def fetch(_code):
            started.set()
            self.unblock.wait(2)
            return minute_fixture()

        worker = self.create(fetch)
        worker.alert_ready.connect(received.append)
        worker.request([CN])
        self.pump_until(started.is_set)
        self.assertFalse(worker.shutdown(wait_ms=5))
        self.unblock.set()
        self.assertTrue(worker.shutdown(wait_ms=500))
        self.app.processEvents()
        self.assertEqual(received, [])

    def test_hide_suppresses_inflight_delivery_and_saved_alerts_seed_cooldown(self):
        called = Event()
        received = []
        def fetch(code):
            if code == CN:
                called.set()
                self.unblock.wait(2)
                return minute_fixture()
            return []

        worker = self.create(fetch)
        worker.alert_ready.connect(received.append)
        worker.request([CN])
        self.pump_until(called.is_set)
        worker.request([])
        self.unblock.set()
        self.pump_until(lambda: worker._batch is None)
        self.assertEqual(received, [])

        saved = SurgeAlert(CN, END, 2.0, 3.0, 102.0)
        restarted = self.create(lambda _code: [])
        restarted.seed([SurgeAlert.from_dict(saved.to_dict())])
        self.now += timedelta(minutes=15)
        restarted.request([CN])
        self.assertIsNone(restarted._batch)


if __name__ == "__main__":
    unittest.main()
