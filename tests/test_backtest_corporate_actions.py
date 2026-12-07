"""Distribution accounting examples with hand-calculated cash and entitlements."""
from copy import deepcopy
from decimal import Decimal
import unittest

from corporate_actions import apply_action, prepare_prices
from strategy_backtest import run_backtest


def bar(stamp, price=100, *, volume=1000, low=None, high=None):
    return dict(date=stamp, open=price, high=price if high is None else high,
                low=price if low is None else low, close=price, volume=volume)


def distribution(**overrides):
    return {**dict(ex_date="2026-05-08", record_date="2026-05-07", pay_date="2026-05-08",
                shares_listed_date="2026-05-08", bonus_ratio=.49, cash_per_share=1.5,
                reference_bonus_ratio=.49, reference_cash_per_share=1.5,
                source_url="synthetic_accounting_example"), **overrides}


ACTION = distribution()
EX_PRICE = (100 - 1.5) / 1.49


def signals(mapping, observed=None):
    def evaluate(prefix, mode):
        if observed is not None:
            observed.append(deepcopy(prefix))
        row = prefix[-1]
        side, stop = mapping.get(row["date"], (None, None))
        return {"signals": [] if side is None else [dict(
            signal=side, kind="first_" + side, signal_id=side + row["date"],
            confirmed_date=row["date"], reference_price=row["close"], stop_price=stop)]}
    return evaluate


class CorporateActionBacktestTests(unittest.TestCase):
    def run_case(self, rows, mapping, **kwargs):
        return run_backtest(rows, "sh688256", start="2026-05-07", initial_cash=100000,
                            interval="5m", cost_bps=kwargs.pop("cost_bps", 0), confirmation="retest", entry_policy="validated",
                            corporate_actions=kwargs.pop("corporate_actions", [ACTION]),
                            signal_fn=signals(mapping), **kwargs)

    def holding_rows(self):
        return [bar("2026-05-07 09:35"), bar("2026-05-07 09:40"), bar("2026-05-07 15:00"),
                bar("2026-05-08 09:35", EX_PRICE), bar("2026-05-08 09:40", EX_PRICE)]

    def test_two_hundred_shares_become_298_with_300_cash_and_no_false_stop(self):
        result = self.run_case(self.holding_rows(), {"2026-05-07 09:35": ("buy", 90)})
        lot = result["open_lots"][0]
        self.assertEqual(lot["quantity"], 298)
        self.assertEqual(lot["entry_value"], 20000)
        self.assertEqual(lot["entry_price"], 100)
        self.assertEqual(lot["cash_dividends_received"], 300)
        self.assertAlmostEqual(lot["stop_price"], (90 - 1.5) / 1.49)
        self.assertFalse(lot["stop_triggered"])
        self.assertFalse(result["trades"])
        self.assertEqual(result["equity_curve"][-1]["cash"], 80300)
        self.assertAlmostEqual(result["metrics"]["final_equity"], 100000)
        self.assertAlmostEqual(lot["total_pnl_including_dividends"], 0)
        self.assertAlmostEqual(result["benchmark"]["final_equity"], 100000)
        self.assertEqual(result["benchmark"]["quantity"], 298)
        self.assertEqual(len([event for event in result["events"] if event["action"] == "corporate_action"]), 1)

    def test_pending_priced_sell_rebases_allocation_and_dividend_is_counted_once(self):
        rows = [bar("2026-05-07 09:35"), bar("2026-05-07 09:40"),
                bar("2026-05-07 14:55"), bar("2026-05-07 15:00", volume=0),
                bar("2026-05-08 09:35", EX_PRICE)]
        result = self.run_case(rows, {rows[0]["date"]: ("buy", 90), rows[2]["date"]: ("sell", 0)})
        sell = result["orders"][1]
        self.assertEqual(sell["quantity"], 298)
        self.assertAlmostEqual(sell["limit_price"], EX_PRICE)
        self.assertEqual(list(sell["lot_allocations"].values()), [298])
        self.assertEqual(sell["fill_date"], rows[-1]["date"])
        self.assertEqual(sell["wait_history"][0]["reason"], "no_volume")
        trade = result["trades"][0]
        self.assertEqual(trade["entry_value"], 20000)
        self.assertEqual(trade["original_entry_quantity"], 200)
        self.assertEqual(trade["cash_dividends_received"], 300)
        self.assertAlmostEqual(trade["pnl"], 0)
        self.assertFalse(result["open_lots"])
        self.assertAlmostEqual(result["metrics"]["final_equity"], 100000)
        adjustment = next(event for event in result["events"] if event["action"] == "corporate_action")["order_adjustments"][0]
        self.assertEqual(adjustment["before"]["quantity"], 200)
        self.assertEqual(adjustment["after"]["quantity"], 298)

    def test_actual_shares_differ_from_treasury_adjusted_reference_ratio(self):
        action = {**ACTION, "bonus_ratio": .4, "cash_per_share": 0, "pay_date": None,
                  "reference_bonus_ratio": .3993, "reference_cash_per_share": 0}
        price = 100 / 1.3993
        rows = [bar("2026-05-07 09:35"), bar("2026-05-07 09:40"), bar("2026-05-08 09:35", price)]
        result = self.run_case(rows, {rows[0]["date"]: ("buy", 90)}, corporate_actions=[action])
        self.assertEqual(result["open_position"]["quantity"], 280)
        self.assertAlmostEqual(result["open_lots"][0]["stop_price"], 90 / 1.3993)
        expected = Decimal(80000) + Decimal(280) * (Decimal(100) / Decimal("1.3993"))
        self.assertAlmostEqual(result["metrics"]["final_equity"], float(expected))
        self.assertAlmostEqual(result["benchmark"]["final_equity"], float(expected))

    def test_pending_buy_rebases_price_but_never_receives_bonus_quantity(self):
        rows = [bar("2026-05-07 15:00"), bar("2026-05-08 09:35", EX_PRICE + 1)]
        result = self.run_case(rows, {rows[0]["date"]: ("buy", 90)})
        order = result["orders"][0]
        self.assertEqual(order["status"], "ACTIVE")
        self.assertEqual(order["quantity"], 200)
        self.assertAlmostEqual(order["limit_price"], EX_PRICE)
        self.assertAlmostEqual(order["stop_price"], (90 - 1.5) / 1.49)
        self.assertFalse(result["open_lots"])
        event = next(event for event in result["events"] if event["action"] == "corporate_action")
        self.assertEqual(event["cash_dividend_total"], 0)

    def test_ex_date_new_purchase_gets_no_old_share_entitlement_and_additions_stay_allowed(self):
        rows = self.holding_rows()
        result = self.run_case(rows, {rows[0]["date"]: ("buy", 90), rows[2]["date"]: ("buy", 90)})
        self.assertEqual(result["counters"]["entries"], 2)
        self.assertEqual(result["open_position"]["quantity"], 498)
        self.assertEqual(result["open_lots"][0]["cash_dividends_received"], 300)
        self.assertNotIn("cash_dividends_received", result["open_lots"][1])
        self.assertEqual(result["open_lots"][1]["quantity"], 200)
        self.assertAlmostEqual(result["open_lots"][1]["entry_value"], 200 * EX_PRICE)

    def test_signal_prefix_is_continuous_but_raw_input_and_past_rows_are_unchanged(self):
        rows = self.holding_rows()
        original = deepcopy(rows)
        received = []
        run_backtest(rows, "sh688256", start="2026-05-07", interval="5m",
                     corporate_actions=[ACTION], signal_fn=signals({}, received))
        self.assertEqual(rows, original)
        for prefix in received:
            self.assertEqual(prefix[:3], original[:min(len(prefix), 3)])
            self.assertTrue(all(abs(row["close"] - 100) < 1e-10 for row in prefix))
        full, _ = prepare_prices(rows, [ACTION])
        past, _ = prepare_prices(rows[:3], [ACTION])
        self.assertEqual(full[:3], past)
        self.assertEqual(ACTION, distribution())

    def test_future_action_leaves_past_results_identical_to_no_actions(self):
        rows = self.holding_rows()
        mapping = {rows[0]["date"]: ("buy", 90)}
        baseline = self.run_case(rows[:3], mapping, corporate_actions=None, end="2026-05-07")
        future = self.run_case(rows, mapping, end="2026-05-07")
        self.assertEqual(future, baseline)
        self.assertEqual(self.run_case(rows[:3], mapping, corporate_actions=[], end="2026-05-07"), baseline)
        delayed_future = {**ACTION, "pay_date": "2026-06-01", "shares_listed_date": "2026-06-01"}
        self.assertEqual(self.run_case(rows, mapping, end="2026-05-07", corporate_actions=[delayed_future]), baseline)

    def test_closed_trade_costs_reconcile_with_cash_after_distribution(self):
        rows = self.holding_rows()
        mapping = {rows[0]["date"]: ("buy", 90), rows[2]["date"]: ("sell", 0)}
        result = self.run_case(rows, mapping, cost_bps=10)
        # Entry outlay 20,000; post-distribution sale value 19,700; dividend 300.
        fees = (Decimal(20000) + Decimal(19700)) * Decimal("0.001")
        self.assertAlmostEqual(result["metrics"]["total_cost"], float(fees))
        self.assertAlmostEqual(result["trades"][0]["pnl"], -float(fees))
        self.assertAlmostEqual(result["metrics"]["final_equity"], 100000 - float(fees))
        self.assertAlmostEqual(result["equity_curve"][-1]["cash"], 100000 - float(fees))

    def test_observed_t_plus_one_stop_stays_armed_across_distribution(self):
        rows = self.holding_rows()
        rows[1]["low"] = 89
        result = self.run_case(rows, {rows[0]["date"]: ("buy", 90)})
        trade = result["trades"][0]
        self.assertEqual(trade["quantity"], 298)
        self.assertEqual(trade["exit_reason"], "stop_deferred_by_cn_t_plus_1")
        self.assertEqual(trade["exit_date"], "2026-05-08 09:35")
        self.assertAlmostEqual(trade["exit_price"], EX_PRICE)
        self.assertAlmostEqual(trade["pnl"], 0)
        self.assertFalse(result["open_lots"])

    def test_multiple_distributions_compound_past_reference_terms_only(self):
        second = {**ACTION, "ex_date": "2026-05-11", "record_date": "2026-05-08",
                  "pay_date": "2026-05-11", "shares_listed_date": "2026-05-11",
                  "bonus_ratio": 0, "reference_bonus_ratio": 0,
                  "cash_per_share": 2, "reference_cash_per_share": 2}
        rows = self.holding_rows() + [bar("2026-05-11 09:35", EX_PRICE - 2)]
        result = self.run_case(rows, {rows[0]["date"]: ("buy", 90)}, corporate_actions=[second, ACTION])
        self.assertEqual(result["open_lots"][0]["cash_dividends_received"], 300 + 298 * 2)
        self.assertAlmostEqual(result["metrics"]["final_equity"], 100000)
        signal_rows, _ = prepare_prices(rows, [second, ACTION])
        self.assertTrue(all(abs(row["close"] - 100) < 1e-10 for row in signal_rows))

    def test_daily_and_other_minute_intervals_support_the_same_accounting(self):
        for interval, stamps in (("1d", ["2026-05-06", "2026-05-07", "2026-05-08"]),
                                 ("30m", ["2026-05-07 10:00", "2026-05-07 10:30", "2026-05-08 10:00"]),
                                 ("60m", ["2026-05-07 10:30", "2026-05-07 11:30", "2026-05-08 10:30"])):
            with self.subTest(interval=interval):
                rows = [bar(stamps[0]), bar(stamps[1]), bar(stamps[2], EX_PRICE)]
                result = run_backtest(rows, "sh688256", start="2026-05-06", interval=interval,
                                      initial_cash=100000, cost_bps=0, corporate_actions=[ACTION],
                                      signal_fn=signals({stamps[0]: ("buy", 90)}))
                self.assertEqual(result["open_position"]["quantity"], 298)
                self.assertAlmostEqual(result["metrics"]["final_equity"], 100000)

    def test_post_distribution_wrong_reference_is_not_silently_repaired(self):
        rows = self.holding_rows()
        def wrong_reference(prefix, mode):
            return {"signals": [dict(signal="buy", signal_id=prefix[-1]["date"],
                                     confirmed_date=prefix[-1]["date"], reference_price=12345, stop_price=0)]}
        result = run_backtest(rows, "sh688256", start="2026-05-07", interval="5m",
                              corporate_actions=[ACTION], signal_fn=wrong_reference)
        self.assertEqual(result["counters"]["entries"], 0)
        self.assertEqual(result["blocked_reasons"]["reference_not_confirmation_close"], len(rows))

    def test_affine_roundoff_does_not_turn_confirmation_limit_into_an_intraday_fill(self):
        # The inverse affine float is 45.769999999999996 rather than 45.77.
        price = 45.77
        rows = [bar("2026-05-07 15:00"), bar("2026-05-08 09:35", price),
                bar("2026-05-08 09:40", price, low=45, high=46)]
        result = self.run_case(rows, {rows[1]["date"]: ("buy", 0)})
        self.assertEqual(result["orders"][0]["fill_phase"], "open")
        self.assertEqual(result["orders"][0]["fill_price"], price)
        self.assertEqual(result["orders"][0]["limit_price"], price)
        self.assertEqual(result["open_lots"][0]["stop_price"], 0)

    def test_delayed_entitlements_malformed_events_and_record_gap_raise_explicitly(self):
        invalid = [({**ACTION, "pay_date": "2026-05-11"}, "Delayed dividend"),
                   ({**ACTION, "shares_listed_date": "2026-05-11"}, "Delayed bonus"),
                   ({**ACTION, "bonus_ratio": -.1}, "nonnegative"),
                   ({**ACTION, "reference_cash_per_share": float("nan")}, "finite"),
                   ({**ACTION, "record_date": "2026-05-08"}, "precede"),
                   ({**ACTION, "record_date": "2026-05-06"}, "entitlement register")]
        for action, message in invalid:
            with self.subTest(message=message), self.assertRaisesRegex(ValueError, message):
                self.run_case(self.holding_rows(), {}, corporate_actions=[action])
        with self.assertRaisesRegex(ValueError, "same ex_date"):
            self.run_case(self.holding_rows(), {}, corporate_actions=[ACTION, ACTION])

    def test_fractional_bonus_allocation_raises_before_mutating_ledger(self):
        lots = [dict(id="lot", quantity=201, stop_price=90, entry_value=20100, entry_cost=0)]
        original = deepcopy(lots)
        _, actions = prepare_prices(self.holding_rows(), [ACTION])
        with self.assertRaisesRegex(ValueError, "Fractional bonus"):
            apply_action(lots, [], [], actions[0], "2026-05-08 09:35", 79900, 200, 80000)
        self.assertEqual(lots, original)


if __name__ == "__main__":
    unittest.main()
