"""Thirty/sixty-minute replay must not turn T+1 into a one-bar lock."""
import unittest

from strategy_backtest import run_backtest


def bar(stamp, price=10, low=None, high=None, close=None, volume=1000):
    close = price if close is None else close
    return dict(date=stamp, open=price, close=close,
                high=max(price, close) + 1 if high is None else high,
                low=min(price, close) - .5 if low is None else low, volume=volume)


def signals(mapping, received=None):
    def evaluate(prefix, mode):
        current = prefix[-1]
        if received is not None:
            received.append(current["date"])
        action, stop = mapping.get(current["date"], (None, None))
        if not action:
            return {"signals": []}
        return {"signals": [dict(signal=action, stop_price=stop, signal_id=action + current["date"],
                                 confirmed_date=current["date"], reference_price=current["close"])]}
    return evaluate


class MinuteBacktestTests(unittest.TestCase):
    def run_case(self, rows, mapping, interval="30m", code="sh600000", **kwargs):
        return run_backtest(rows, code, start="2026-09-28", interval=interval,
                            initial_cash=10000, cost_bps=0, signal_fn=signals(mapping), **kwargs)

    def test_next_minute_bar_executes_a_confirmed_signal_without_waiting_next_day(self):
        rows = [bar("2026-09-28 10:00"), bar("2026-09-28 10:30", price=11)]
        result = self.run_case(rows, {rows[0]["date"]: ("buy", 0)})
        self.assertEqual(result["orders"][0]["fill_date"], "2026-09-28 10:30")
        self.assertEqual(result["orders"][0]["fill_price"], 11)
        self.assertEqual(result["interval"], "30m")

    def test_cn_stop_waits_for_next_date_through_many_minute_bars(self):
        rows = [bar("2026-09-28 10:00"), bar("2026-09-28 10:30", low=8, close=8.5),
                bar("2026-09-28 11:00", price=11), bar("2026-09-28 14:00", price=11),
                bar("2026-09-29 10:00", price=7)]
        result = self.run_case(rows, {rows[0]["date"]: ("buy", 9)})
        self.assertEqual(len(result["trades"]), 1)
        self.assertEqual(result["trades"][0]["exit_date"], "2026-09-29 10:00")
        self.assertEqual(result["trades"][0]["exit_price"], 7)
        self.assertEqual(result["metrics"]["final_equity"], 9700)

    def test_cn_sell_signal_order_also_waits_for_next_date(self):
        rows = [bar("2026-09-28 10:00"), bar("2026-09-28 10:30"), bar("2026-09-28 11:00"),
                bar("2026-09-28 11:30", price=11), bar("2026-09-29 10:00", price=12)]
        result = self.run_case(rows, {rows[0]["date"]: ("buy", 0), rows[2]["date"]: ("sell", 0)})
        order = result["orders"][1]
        self.assertEqual(order["fill_date"], "2026-09-29 10:00")
        self.assertEqual(order["fill_price"], 12)
        self.assertEqual(order["wait_history"][0]["reason"], "insufficient_sellable_quantity_t_plus_1")

    def test_hk_can_sell_later_bar_on_same_date(self):
        rows = [bar("2026-09-28 10:30"), bar("2026-09-28 11:30"), bar("2026-09-28 14:00", price=11)]
        result = self.run_case(rows, {rows[0]["date"]: ("buy", 0), rows[1]["date"]: ("sell", 0)},
                               interval="60m", code="hk01810")
        self.assertEqual(result["trades"][0]["entry_date"][:10], result["trades"][0]["exit_date"][:10])
        self.assertEqual(result["trades"][0]["exit_price"], 11)

    def test_inclusive_end_and_warmup_use_dates_but_confirmation_keeps_time(self):
        rows = [bar("2026-09-27 15:00"), bar("2026-09-28 10:00"), bar("2026-09-28 15:00"),
                {**bar("2026-09-29 10:00"), "close": -1}]
        observed = []
        result = run_backtest(rows, "sh600000", start="2026-09-28", end="2026-09-28", interval="30m",
                              signal_fn=signals({rows[2]["date"]: ("buy", 0)}, observed))
        self.assertEqual(observed, ["2026-09-28 10:00", "2026-09-28 15:00"])
        self.assertEqual(result["counters"]["warmup_bars"], 1)
        self.assertEqual(result["last_test_date"], "2026-09-28 15:00")
        self.assertEqual(result["orders"][0]["wait_reason"], "no_next_session_in_dataset")

    def test_granularity_and_order_are_strict(self):
        for rows, interval in (([bar("2026-09-28")], "30m"),
                               ([bar("2026-09-28 10:00")], "1d"),
                               ([bar("2026-09-28 10:30"), bar("2026-09-28 10:00")], "30m"),
                               ([bar("2026-09-28 10:00"), bar("2026-09-28 10:00")], "30m")):
            with self.subTest(interval=interval), self.assertRaises(ValueError):
                self.run_case(rows, {}, interval=interval)


if __name__ == "__main__":
    unittest.main()
