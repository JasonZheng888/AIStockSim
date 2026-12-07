"""Independent hand-calculated examples for the daily research ledger."""
from decimal import Decimal
import unittest

from strategy_backtest import run_backtest


def bar(day, open_=10, high=11, low=9.5, close=10, volume=1000):
    return dict(date=f"2026-09-{day:02d}", open=open_, high=high, low=low, close=close, volume=volume)


def signal_map(mapping, observed=None):
    def evaluate(prefix, mode):
        row = prefix[-1]
        if observed is not None:
            observed.append(row["date"])
        signal = mapping.get(row["date"])
        if signal is None:
            return {"signals": []}
        side, stop = signal
        return {"signals": [{"signal": side, "signal_id": side + row["date"],
                             "confirmed_date": row["date"], "reference_price": row["close"], "stop_price": stop}]}
    return evaluate


class IndependentAccountingTests(unittest.TestCase):
    def run_case(self, rows, mapping, **kwargs):
        return run_backtest(rows, "sh600000", start="2026-09-01", initial_cash=10000,
                            cost_bps=0, signal_fn=signal_map(mapping), **kwargs)

    def test_each_batch_exits_at_its_own_price(self):
        result = self.run_case([bar(1), bar(2), bar(3), bar(4, low=6, close=8)],
                              {"2026-09-01": ("buy", 9), "2026-09-02": ("buy", 7)})
        # Spend 2000 on two batches; receive 900 + 700 on their distinct exits.
        self.assertEqual([(t["stop_price"], t["exit_price"]) for t in result["trades"]], [(9, 9), (7, 7)])
        self.assertEqual(result["metrics"]["final_equity"], 9600)

    def test_untriggered_batch_survives_another_batchs_stop(self):
        result = self.run_case([bar(1), bar(2), bar(3), bar(4, low=8, close=8.5)],
                              {"2026-09-01": ("buy", 9), "2026-09-02": ("buy", 7)})
        self.assertEqual(len(result["trades"]), 1)
        self.assertEqual(result["trades"][0]["exit_price"], 9)
        self.assertEqual(result["open_lots"][0]["stop_price"], 7)
        self.assertFalse(result["open_lots"][0]["stop_triggered"])
        self.assertEqual(result["metrics"]["final_equity"], 9750)

    def test_another_stop_does_not_arm_today_batch_for_t_plus_one(self):
        result = self.run_case([bar(1), bar(2), bar(3, low=8, close=8.5),
                               bar(4, open_=11, high=12, low=10, close=11)],
                              {"2026-09-01": ("buy", 9), "2026-09-02": ("buy", 7)})
        self.assertEqual(len(result["trades"]), 1)
        self.assertEqual(result["open_lots"][0]["stop_price"], 7)
        self.assertFalse(result["open_lots"][0]["stop_triggered"])

    def test_regular_opening_sale_funds_earlier_waiting_buy(self):
        result = run_backtest([bar(1), bar(2), bar(3, volume=0),
                               bar(4, open_=7, high=8, low=6, close=7)],
                             "sh600000", start="2026-09-01", initial_cash=1000, cost_bps=0,
                             signal_fn=signal_map({"2026-09-01": ("buy", 0),
                                                   "2026-09-02": ("buy", 0), "2026-09-03": ("sell", 0)}))
        self.assertEqual(result["orders"][1]["fill_phase"], "open")
        self.assertEqual(result["orders"][1]["fill_price"], 7)
        self.assertEqual(result["metrics"]["final_equity"], 700)
        self.assertEqual(result["open_position"]["quantity"], 100)

    def test_decimal_cash_and_costs_match_closed_and_open_batches(self):
        mapping = {"2026-09-01": ("buy", 0), "2026-09-02": ("buy", 0), "2026-09-03": ("sell", 0)}
        rows = [bar(1), bar(2), bar(3, open_=12, high=13, low=11, close=12),
                bar(4, open_=15, high=16, low=14, close=15)]
        result = run_backtest(rows, "sh600000", start="2026-09-01", initial_cash=10000,
                              cost_bps=10, signal_fn=signal_map(mapping))
        bought = Decimal(100) * (Decimal(10) + Decimal(12))
        sold = Decimal(200) * Decimal(15)
        fees = (bought + sold) * Decimal("0.001")
        self.assertAlmostEqual(result["metrics"]["total_cost"], float(fees))
        self.assertAlmostEqual(sum(t["pnl"] for t in result["trades"]), float(sold - bought - fees))
        self.assertAlmostEqual(result["metrics"]["final_equity"], float(Decimal(10000) + sold - bought - fees))
        open_result = run_backtest(rows[:3], "sh600000", start="2026-09-01", initial_cash=10000,
                                   cost_bps=10, signal_fn=signal_map(mapping))
        self.assertAlmostEqual(open_result["metrics"]["final_equity"], 10197.8)
        self.assertAlmostEqual(sum(l["unrealized_pnl"] for l in open_result["open_lots"]), 197.8)

    def test_end_date_excludes_future_before_validation_and_signal_evaluation(self):
        observed = []
        result = run_backtest([bar(1), bar(2), {**bar(3), "close": -999}], "sh600000",
                              start="2026-09-01", end="2026-09-02",
                              signal_fn=signal_map({"2026-09-02": ("buy", 0)}, observed))
        self.assertEqual(observed, ["2026-09-01", "2026-09-02"])
        self.assertEqual(result["orders"][0]["wait_reason"], "no_next_session_in_dataset")
        self.assertEqual(result["last_test_date"], "2026-09-02")
        with self.assertRaises(ValueError):
            run_backtest([], "sh600000", start="2026-09-03", end="2026-09-02")


if __name__ == "__main__":
    unittest.main()
