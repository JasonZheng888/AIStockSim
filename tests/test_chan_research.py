"""Diagnostics must explain the live algorithm without changing its events."""

from copy import deepcopy
import json
import unittest
from unittest.mock import patch

from chan_research import build_chan_research
from chan_strategy import analyze_chan
from test_chan_strategy import bars_from_prices, swing_prices
from test_chan_timestamps import minute_rows


class ChanResearchTests(unittest.TestCase):
    def setUp(self):
        self.rows = bars_from_prices(swing_prices([12, 8, 11, 9, 14, 12]))

    def test_signal_is_same_source_and_lag_counts_bars_not_calendar_days(self):
        # A weekend does not turn a one-bar confirmation into three bars.
        self.rows[-2]["date"] = "2025-02-07"
        self.rows[-1]["date"] = "2025-02-10"
        before = deepcopy(self.rows)
        report = build_chan_research(self.rows)
        self.assertEqual(self.rows, before)
        self.assertEqual(report["signals"]["buy_count"], 1)
        event = dict(report["signals"]["events"][0])
        self.assertEqual(event.pop("confirmation_lag_bars"), 1)
        self.assertEqual(event, analyze_chan(self.rows)["signal_history"][0])
        self.assertEqual(report["signals"]["by_kind"]["third_buy"], 1)
        json.dumps(report, ensure_ascii=False, allow_nan=False)

    def test_end_is_cut_before_analysis_and_future_price_cannot_leak(self):
        end = self.rows[-2]["date"]
        report = build_chan_research(self.rows, end=end)
        changed = deepcopy(self.rows)
        changed[-1].update(open=9999, high=10000, low=9998, close=9999)
        self.assertEqual(report, build_chan_research(changed, end=end))
        self.assertEqual(report["signals"]["total"], 0)
        self.assertEqual(report["latest"]["signal"], "wait")
        self.assertEqual(report["data"]["excluded_after_end"], 1)
        self.assertEqual(report["window"]["last_bar"], end)

    def test_start_filters_confirmation_not_pivot_and_preserves_warmup(self):
        confirm = self.rows[-1]["date"]
        report = build_chan_research(self.rows, start=confirm, end=confirm)
        self.assertEqual(report["signals"]["buy_count"], 1)
        self.assertLess(report["signals"]["events"][0]["pivot_date"], confirm)
        self.assertEqual(report["window"]["warmup_bars"], len(self.rows) - 1)
        self.assertEqual(report["window"]["interval_bars"], 1)
        after = build_chan_research(self.rows, start="2026-01-01")
        self.assertEqual(after["signals"]["total"], 0)
        self.assertIsNotNone(after["latest"]["last_confirmation"])
        self.assertIsNone(after["latest"]["interval_last_confirmation"])

    def test_short_data_reports_structural_evidence_not_arbitrary_minimum(self):
        report = build_chan_research(self.rows[:2])
        codes = {note["code"] for note in report["diagnostics"]}
        self.assertIn("insufficient_raw_bars", codes)
        self.assertIn("fewer_than_three_locked_strokes", codes)
        self.assertIn("no_confirmed_center", codes)
        # This known 24-bar example already has a valid buy. No 60/120-bar gate.
        good = build_chan_research(self.rows)
        self.assertEqual(good["latest"]["signal"], "buy")
        self.assertNotIn("no_confirmed_center", {note["code"] for note in good["diagnostics"]})

    def test_only_observed_state_is_explained_and_gap_is_not_a_buy_gate(self):
        analysis = analyze_chan(self.rows)
        analysis["structures"]["segment_pending"] = {"status": "pending_gap_confirmation", "reason": "等待反向特征序列。"}
        with patch("chan_research.analyze_chan", return_value=analysis):
            report = build_chan_research(self.rows)
        self.assertEqual(report["signals"]["buy_count"], 1)
        note = next(note for note in report["diagnostics"] if note["code"] == "segment_diagnostic_pending")
        self.assertEqual(note["scope"], "model_scope")
        self.assertIn("不参与买卖条件", note["message"])

    def test_modes_do_not_create_counterfactual_rejection_counts(self):
        rows = bars_from_prices(swing_prices([15, 10, 13, 8, 14, 10]))
        third = build_chan_research(rows)
        second = build_chan_research(rows, mode="second_third")
        self.assertEqual(third["signals"]["buy_count"], 0)
        self.assertEqual(second["signals"]["by_kind"]["second_buy"], 1)
        config = next(note for note in third["diagnostics"] if note["code"] == "configured_buy_types")
        self.assertIn("second_buy", config["evidence"]["disabled"])
        self.assertNotIn("rejected_count", config["evidence"])

    def test_data_errors_and_invalid_windows_cannot_yield_events(self):
        rows = deepcopy(self.rows)
        rows[0]["high"] = rows[0]["low"] - 1
        report = build_chan_research(rows)
        self.assertEqual(report["status"], "data_error")
        self.assertEqual(report["signals"]["total"], 0)
        for kwargs in ({"start": "2025-03-01", "end": "2025-02-01"}, {"end": "20250201"}, {"start": "bad"}):
            with self.assertRaises(ValueError):
                build_chan_research(self.rows, **kwargs)
        empty = build_chan_research([], end="2025-01-01")
        self.assertEqual(empty["data"]["bars"], 0)
        self.assertIsNone(empty["latest"]["last_confirmation"])

    def test_minute_window_includes_entire_end_day_but_excludes_future_day(self):
        for interval in ("30m", "60m"):
            rows = minute_rows(self.rows, interval)
            end = rows[-1]["date"][:10]
            future = {"date": "2025-02-01 10:00", "open": 1000, "high": 1001, "low": 999, "close": 1000}
            report = build_chan_research(rows + [future], start=end, end=end, interval=interval)
            self.assertEqual(report["signals"]["by_kind"]["third_buy"], 1)
            self.assertEqual(report["latest"]["last_confirmation"]["confirmed_date"], rows[-1]["date"])
            self.assertEqual(report["signals"]["events"][0]["confirmation_lag_bars"], 1)
            self.assertEqual(report["signals"]["confirmation_lag_bars"]["unit"], "input_bars")
            self.assertEqual(report["interval"], interval)
            self.assertNotIn("日线", report["strategy"])
            self.assertNotIn("日K", report["signals"]["events"][0]["reason"])
            self.assertEqual(report["data"]["excluded_after_end"], 1)
            future.update(open=2, high=3, low=1, close=2)
            self.assertEqual(report, build_chan_research(rows + [future], start=end, end=end, interval=interval))
            before = build_chan_research(rows, end=rows[0]["date"][:10], interval=interval)
            self.assertEqual(before["signals"]["buy_count"], 0)

    def test_interval_and_timestamp_granularity_must_agree(self):
        for rows, interval in ((self.rows, "30m"), (minute_rows(self.rows), "1d"), (self.rows, "5m")):
            with self.assertRaises(ValueError):
                build_chan_research(rows, interval=interval)
        mixed = minute_rows(self.rows)
        mixed[0]["date"] = mixed[0]["date"][:10]
        with self.assertRaises(ValueError):
            build_chan_research(mixed, interval="30m")


if __name__ == "__main__":
    unittest.main()
