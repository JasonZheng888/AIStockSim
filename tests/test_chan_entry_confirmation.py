"""A structural candidate must not trade before its later failed retest."""

from copy import deepcopy
from datetime import date, timedelta
import unittest

from chan_research import build_chan_research
from chan_strategy import analyze_chan
from test_chan_strategy import bars_from_prices, swing_prices


def append_bars(rows, values):
    result = deepcopy(rows)
    start = date.fromisoformat(result[-1]["date"])
    for index, (high, low, close) in enumerate(values, 1):
        result.append({"date": (start + timedelta(days=index)).isoformat(),
                       "open": close, "high": high, "low": low, "close": close})
    return result


class ChanEntryConfirmationTests(unittest.TestCase):
    def setUp(self):
        self.candidate = bars_from_prices(swing_prices([12, 8, 11, 9, 14, 12]))
        self.retest = append_bars(self.candidate, [
            (13.6, 12.8, 13.2), (12.7, 12.1, 12.5), (13.8, 12.9, 13.2),
        ])

    def test_original_fractal_is_only_a_candidate_and_legacy_is_preserved(self):
        old = analyze_chan(self.candidate)
        self.assertEqual(old, analyze_chan(self.candidate, confirmation="legacy"))
        fixed = analyze_chan(self.candidate, confirmation="retest")
        self.assertEqual(old["signal"], "buy")
        self.assertEqual(fixed["signal"], "wait")
        self.assertEqual(fixed["signal_history"], [])
        self.assertEqual(fixed["confirmation_summary"], {
            "candidate_count": 1, "pending": 1, "invalidated": 0, "confirmed": 0,
        })
        self.assertEqual(fixed["candidate_history"][0]["status"], "candidate")
        self.assertEqual(fixed["candidate_history"][0]["confirmed_date"], old["confirmed_date"])

    def test_full_later_failed_probe_has_its_own_executable_confirmation(self):
        old = analyze_chan(self.candidate)
        fixed = analyze_chan(self.retest, confirmation="retest")
        self.assertEqual(fixed["signal"], "buy")
        event = fixed["signal_history"][0]
        self.assertEqual(event["confirmed_date"], self.retest[-1]["date"])
        self.assertEqual(event["candidate_confirmed_date"], self.candidate[-1]["date"])
        self.assertEqual(event["retest_pivot_date"], self.retest[-2]["date"])
        self.assertEqual(event["pivot_date"], old["pivot_date"])
        self.assertEqual(event["reference_price"], 13.2)
        self.assertEqual(event["stop_price"], old["stop_price"])
        self.assertIn(":retest:", event["signal_id"])
        self.assertFalse(event["confirmation_details"]["recursive_level_complete"])
        self.assertEqual(event["confirmation_details"]["additional_confirmation_bars"], 3)
        self.assertEqual(fixed["confirmation_summary"]["confirmed"], 1)
        self.assertEqual(analyze_chan(self.retest[:-1], confirmation="retest")["signal"], "wait")

    def test_new_bottom_high_low_relation_without_recovery_close_is_insufficient(self):
        weak = deepcopy(self.retest)
        weak[-1].update(open=12.25, close=12.25, low=12.2)
        fixed = analyze_chan(weak, confirmation="retest")
        # There is a new bottom fractal, but its right bar closes below the
        # middle high 12.7. Merely finding another fractal cannot trade.
        self.assertEqual(fixed["structures"]["fractals"][-1]["kind"], "bottom")
        self.assertEqual(fixed["signal_history"], [])
        self.assertEqual(fixed["confirmation_summary"]["pending"], 1)

    def test_touching_original_protection_cancels_even_if_price_later_recovers(self):
        failed = append_bars(self.candidate, [
            (13.6, 12.8, 13.2), (13.7, 11.8, 13.2),
            (13.6, 12.8, 13.2), (12.7, 12.1, 12.5), (13.8, 12.9, 13.2),
        ])
        result = analyze_chan(failed, confirmation="retest")
        original_id = analyze_chan(self.candidate)["signal_id"]
        self.assertFalse(any(event.get("candidate_signal_id") == original_id for event in result["signal_history"]))
        invalid = next(event for event in result["confirmation_history"]
                       if event["candidate_signal_id"] == original_id and event["status"] == "candidate_invalidated")
        self.assertEqual(invalid["confirmed_date"], failed[len(self.candidate) + 1]["date"])
        self.assertEqual(invalid["observed_low"], 11.8)

    def test_raw_low_swallowed_by_directional_inclusion_still_invalidates(self):
        contained = append_bars(self.candidate, [
            (13.6, 12.8, 13.2), (13.7, 11.7, 13.2),
        ])
        result = analyze_chan(contained, confirmation="retest")
        self.assertEqual(result["standard_bar_count"], analyze_chan(contained[:-1])["standard_bar_count"])
        self.assertEqual(result["confirmation_summary"]["invalidated"], 1)
        self.assertEqual(result["pending_candidates"], [])

    def test_original_three_bars_cannot_be_reused_as_later_retest(self):
        early = append_bars(self.candidate, [(13.6, 12.8, 13.2), (13.8, 13.0, 13.4)])
        result = analyze_chan(early, confirmation="retest")
        self.assertEqual(result["signal_history"], [])
        self.assertEqual(result["confirmation_summary"]["pending"], 1)

    def test_sells_keep_original_confirmation_without_waiting_for_extra_probe(self):
        sell_rows = bars_from_prices([30 - value for value in swing_prices([12, 8, 11, 9, 14, 12])])
        old = analyze_chan(sell_rows)
        fixed = analyze_chan(sell_rows, confirmation="retest")
        self.assertEqual(fixed["signal"], "sell")
        self.assertEqual(fixed["signal_history"], old["signal_history"])
        self.assertEqual(fixed["confirmation_summary"]["candidate_count"], 0)

    def test_future_extension_never_rewrites_candidate_or_confirmation_journal(self):
        rows = append_bars(self.retest, [(14, 13.1, 13.5), (13.2, 10.8, 11.2)])
        full = analyze_chan(rows, "second_third", confirmation="retest")
        for size in range(1, len(rows) + 1):
            with self.subTest(size=size):
                cutoff = rows[size - 1]["date"]
                prefix = analyze_chan(rows[:size], "second_third", confirmation="retest")
                for key in ("signal_history", "candidate_history", "confirmation_history"):
                    expected = [event for event in full[key] if event["confirmed_date"] <= cutoff]
                    self.assertEqual(prefix[key], expected)

    def test_research_counts_candidates_separately_and_respects_end_before_future(self):
        end = self.candidate[-1]["date"]
        pending = build_chan_research(self.retest, end=end, confirmation="retest")
        self.assertEqual(pending["signals"]["buy_count"], 0)
        self.assertEqual(pending["candidates"]["total"], 1)
        self.assertEqual(pending["confirmation_summary"]["pending"], 1)
        report = build_chan_research(self.retest, start=end, confirmation="retest")
        self.assertEqual(report["signals"]["buy_count"], 1)
        self.assertEqual(report["candidates"]["transition_counts"], {
            "candidate_pending": 1, "candidate_confirmed": 1,
        })
        self.assertEqual(report["signals"]["events"][0]["confirmation_lag_bars"], 4)

    def test_invalid_confirmation_cannot_produce_signal_or_mutate_input(self):
        original = deepcopy(self.retest)
        invalid = analyze_chan(self.retest, confirmation="anything")
        self.assertEqual(invalid["status"], "data_error")
        self.assertEqual(invalid["signal_history"], [])
        analyze_chan(self.retest, confirmation="retest")
        self.assertEqual(self.retest, original)


if __name__ == "__main__":
    unittest.main()
