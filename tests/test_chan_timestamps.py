"""Minute labels retain causal event times without changing price geometry."""

from copy import deepcopy
from datetime import date, timedelta
import unittest

from chan_strategy import analyze_chan
from test_chan_strategy import bars_from_prices, swing_prices


def minute_rows(rows, interval="30m"):
    slots = ("10:00", "10:30", "11:00", "11:30", "13:30", "14:00", "14:30", "15:00") if interval == "30m" else ("10:30", "11:30", "14:00", "15:00")
    result = deepcopy(rows)
    for index, row in enumerate(result):
        day = date(2025, 1, 6) + timedelta(days=index // len(slots))
        row["date"] = f"{day.isoformat()} {slots[index % len(slots)]}"
    return result


class ChanTimestampTests(unittest.TestCase):
    def test_minute_events_keep_full_timestamp_and_every_prefix_is_causal(self):
        daily = bars_from_prices(swing_prices([12, 8, 11, 9, 14, 12]))
        reference = analyze_chan(daily)["signal_history"][0]
        for interval in ("30m", "60m"):
            rows = minute_rows(daily, interval)
            full = analyze_chan(rows)
            event = full["signal_history"][0]
            self.assertEqual(event["kind"], reference["kind"])
            self.assertEqual(event["stop_price"], reference["stop_price"])
            self.assertEqual(event["reference_price"], reference["reference_price"])
            self.assertEqual(event["pivot_date"], rows[-2]["date"])
            self.assertEqual(event["confirmed_date"], rows[-1]["date"])
            self.assertIn(rows[-1]["date"], event["signal_id"])
            for length in range(1, len(rows) + 1):
                prefix = analyze_chan(rows[:length])
                for key in ("signal_history", "center_history", "divergence_history"):
                    self.assertEqual(prefix[key], [item for item in full[key] if item["confirmed_date"] <= rows[length - 1]["date"]])

    def test_noncanonical_mixed_duplicate_and_backward_timestamps_fail_closed(self):
        rows = minute_rows(bars_from_prices(swing_prices([12, 8, 11, 9, 14, 12])))
        invalid = ("2025-01-06T10:00", "2025-1-06 10:00", "2025-01-06 10:0",
                   "2025-01-06 10:00:00", "2025-01-06 10:00+08:00", "20250106",
                   "2025-02-30 10:00", "2025-01-06 24:00", "2025-01-06")
        for timestamp in invalid:
            changed = deepcopy(rows)
            changed[0]["date"] = timestamp
            result = analyze_chan(changed)
            self.assertEqual(result["status"], "data_error", timestamp)
            self.assertEqual(result["signal_history"], [])
        for other in (0, 2):
            changed = deepcopy(rows)
            changed[1]["date"] = changed[other]["date"]
            self.assertEqual(analyze_chan(changed)["status"], "data_error")

    def test_later_minute_prices_cannot_change_prior_confirmation(self):
        rows = minute_rows(bars_from_prices(swing_prices([12, 8, 11, 9, 14, 12])))
        expected = analyze_chan(rows)["signal_history"]
        self.assertTrue(expected)
        for close in (1, 1000):
            extra = {"date": "2025-02-01 10:00", "open": close, "high": close + .2,
                     "low": close - .2, "close": close}
            later = analyze_chan(rows + [extra])["signal_history"]
            self.assertEqual([event for event in later if event["confirmed_date"] <= rows[-1]["date"]], expected)


if __name__ == "__main__":
    unittest.main()
