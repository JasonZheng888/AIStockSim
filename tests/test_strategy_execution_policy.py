"""Causal order-policy cases; synthetic prices and isolated account fixtures."""
import datetime as dt
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import StockTradingSim as sim
from strategy_backtest import run_backtest


def bar(stamp, opening=10, high=None, low=None, close=None, volume=1000):
    close = opening if close is None else close
    return dict(date=stamp, open=opening, high=max(opening, close) if high is None else high,
                low=min(opening, close) if low is None else low, close=close, volume=volume)


def signals(mapping):
    def evaluate(prefix, mode):
        row = prefix[-1]
        return {"signals": [dict(signal=side, kind=side, signal_id=f"{row['date']}-{i}",
                                 confirmed_date=row["date"], reference_price=row["close"], stop_price=stop)
                            for i, (side, stop) in enumerate(mapping.get(row["date"], []))]}
    return evaluate


class BacktestEntryPolicyTests(unittest.TestCase):
    def run_case(self, rows, mapping, **kwargs):
        return run_backtest(rows, "sh600000", start="2026-09-01", end="2026-09-04",
                            initial_cash=10000, cost_bps=0, entry_policy="validated",
                            signal_fn=signals(mapping), **kwargs)

    def test_gap_below_protection_cancels_before_buy_and_no_cost(self):
        result = self.run_case([bar("2026-09-01"), bar("2026-09-02", 8)],
                               {"2026-09-01": [("buy", 9)]})
        self.assertEqual(result["orders"][0]["status"], "CANCELLED")
        self.assertEqual(result["orders"][0]["limit_price"], 10)
        self.assertEqual(result["cancelled_reasons"], {"buy_setup_invalidated": 1})
        self.assertEqual(result["metrics"]["final_equity"], 10000)
        self.assertEqual(result["metrics"]["total_cost"], 0)

    def test_gap_above_limit_is_not_chased_and_expires_after_two_attempts(self):
        rows = [bar("2026-09-01"), bar("2026-09-02", 12, low=11),
                bar("2026-09-03", 12, low=11), bar("2026-09-04", 10)]
        result = self.run_case(rows, {"2026-09-01": [("buy", 9)]}, buy_order_ttl_bars=2)
        order = result["orders"][0]
        self.assertEqual((order["limit_price"], order["entry_attempt_bars"]), (10, 2))
        self.assertEqual((order["status"], order["cancel_date"]), ("CANCELLED", "2026-09-03"))
        self.assertEqual(result["counters"]["entries"], 0)

    def test_zero_volume_bar_does_not_consume_buy_duration(self):
        rows = [bar("2026-09-01"), bar("2026-09-02", 12, volume=0), bar("2026-09-03", 10)]
        result = self.run_case(rows, {"2026-09-01": [("buy", 9)]}, buy_order_ttl_bars=1)
        self.assertEqual(result["orders"][0]["fill_date"], "2026-09-03")
        self.assertEqual(result["orders"][0]["entry_attempt_bars"], 1)

    def test_valid_lower_open_gets_price_improvement(self):
        result = self.run_case([bar("2026-09-01"), bar("2026-09-02", 9.5)],
                               {"2026-09-01": [("buy", 9)]})
        self.assertEqual(result["orders"][0]["limit_price"], 10)
        self.assertEqual(result["orders"][0]["fill_price"], 9.5)

    def test_future_low_does_not_cancel_earlier_open_fill(self):
        rows = [bar("2026-09-01"), bar("2026-09-02", 10, low=8, close=8),
                bar("2026-09-03", 8)]
        result = self.run_case(rows, {"2026-09-01": [("buy", 9)]})
        self.assertEqual(result["counters"]["entries"], 1)
        self.assertEqual(result["trades"][0]["exit_date"], "2026-09-03")
        self.assertEqual(result["trades"][0]["exit_reason"], "stop_deferred_by_cn_t_plus_1")
        self.assertEqual(result["cancelled_reasons"], {})

    def test_unfilled_opportunity_invalidated_by_completed_low_does_not_revive(self):
        rows = [bar("2026-09-01"), bar("2026-09-02", 11, low=8, close=10),
                bar("2026-09-03", 10)]
        result = run_backtest(rows, "sh600000", start="2026-09-01", end="2026-09-04",
                              initial_cash=900, cost_bps=0, entry_policy="validated",
                              signal_fn=signals({"2026-09-01": [("buy", 9)]}))
        self.assertEqual(result["orders"][0]["cancel_date"], "2026-09-02")
        self.assertEqual(result["orders"][0]["status"], "CANCELLED")

    def test_exit_repricing_preserves_t_plus_one_exit_without_new_signal(self):
        rows = [bar("2026-09-01 10:30"), bar("2026-09-01 11:30"),
                bar("2026-09-01 14:00", 9.5), bar("2026-09-02 10:30", 8)]
        mapping = {rows[0]["date"]: [("buy", 0)], rows[1]["date"]: [("sell", 0)]}
        result = self.run_case(rows, mapping, interval="60m", exit_reprice_bars=1)
        self.assertEqual(result["trades"][0]["exit_date"], "2026-09-02 10:30")
        self.assertEqual(result["trades"][0]["exit_price"], 8)
        self.assertEqual(len(result["orders"][1]["repricing_history"]), 1)
        old = self.run_case(rows, mapping, interval="60m")
        self.assertEqual(old["orders"][1]["status"], "ACTIVE")

    def test_buy_expiry_never_cancels_existing_protective_exit(self):
        rows = [bar("2026-09-01"), bar("2026-09-02", 10),
                bar("2026-09-03", 8, volume=0), bar("2026-09-04", 7)]
        result = self.run_case(rows, {"2026-09-01": [("buy", 9)]},
                               buy_order_ttl_bars=1, exit_reprice_bars=1)
        self.assertEqual(result["trades"][0]["exit_price"], 7)
        self.assertEqual(result["orders"][1]["status"], "FILLED")

    def test_invalid_duration_is_rejected(self):
        for duration in (0, -1, True, 1.5):
            with self.subTest(duration=duration), self.assertRaises(ValueError):
                self.run_case([bar("2026-09-01")], {}, buy_order_ttl_bars=duration)


class LiveEntryPolicyTests(unittest.TestCase):
    def host(self, *, local=True, policy="validated"):
        store = sim.PortfolioStore.__new__(sim.PortfolioStore)
        store.data = store._default()
        store.data["cash"] = 1000
        store.save = Mock()
        order = dict(id="fixture", code="sh600000", action="BUY", status="ACTIVE", qty=100,
                     limit_price=10, structure_stop=9, signal_confirmed_at="2026-09-01",
                     operator="本地策略", local_entry_policy=policy)
        if local:
            order["local_signal_id"] = "fixture-buy"
        store.data["pending_orders"] = [order]
        quote = sim.Quote("sh600000", "测试", 8.5, 0, 0, "10:00:00", "fixture", "CNY", "2026-09-02")
        return SimpleNamespace(store=store, quote_cache={"sh600000": quote},
                               risk_violations_for_order=Mock(return_value=[]))

    def match(self, host):
        with patch.object(sim, "quote_freshness_error", return_value=None), \
             patch.object(sim, "trading_time_error", return_value=None):
            return sim.MainWindow.try_execute_pending_orders(host)

    def test_invalid_local_entry_releases_frozen_cash_without_trade(self):
        host = self.host()
        self.assertEqual(host.store.available_cash(), 0)
        self.assertEqual(self.match(host), 0)
        self.assertEqual(host.store.data["pending_orders"][0]["status"], "CANCELLED")
        self.assertEqual(host.store.available_cash(), 1000)
        self.assertEqual(host.store.data["trades"], [])

    def test_ordinary_manual_order_retains_its_price_semantics(self):
        host = self.host(local=False)
        self.assertEqual(self.match(host), 1)
        self.assertEqual(host.store.data["lots"][0]["buy_price"], 8.5)

    def test_explicit_legacy_order_can_be_compared(self):
        host = self.host(policy="legacy")
        self.assertEqual(self.match(host), 1)

    def test_known_completed_history_break_prevents_rebound_entry(self):
        host = self.host()
        host.quote_cache["sh600000"].price = 10
        host.daily_kline_dicts = lambda code: [bar("2026-09-01", 10, low=8),
                                                bar("2026-09-02", 10, low=8)]
        self.assertEqual(self.match(host), 0)
        order = host.store.data["pending_orders"][0]
        self.assertEqual(order["cancel_reason"], "buy_setup_invalidated_history")

    def test_future_incomplete_history_does_not_cancel_valid_entry(self):
        host = self.host()
        host.quote_cache["sh600000"].price = 10
        host.daily_kline_dicts = lambda code: [bar("2099-01-01", 10, low=8)]
        self.assertEqual(self.match(host), 1)

    def test_previously_invalidated_same_signal_cannot_be_reissued(self):
        host = self.host()
        host.quote_cache["sh600000"].price = 10
        host.store.data["pending_orders"].insert(0, dict(id="invalid-old", status="CANCELLED",
             local_signal_id="fixture-buy", cancel_reason="buy_setup_invalidated"))
        self.assertEqual(self.match(host), 0)
        self.assertEqual(host.store.data["pending_orders"][-1]["cancel_reason"], "buy_setup_invalidated_history")

    def test_user_cancellation_does_not_invalidate_the_signal(self):
        host = self.host()
        host.quote_cache["sh600000"].price = 10
        host.store.data["pending_orders"].insert(0, dict(id="user-old", status="CANCELLED",
             local_signal_id="fixture-buy", cancel_reason="user_cancelled"))
        self.assertEqual(self.match(host), 1)

    def test_expired_strategy_order_releases_cash_even_without_quote(self):
        host = self.host()
        host.store.data["pending_orders"][0]["local_expires_at"] = "2000-01-01 15:05:00"
        host.quote_cache.clear()
        self.assertEqual(self.match(host), 0)
        self.assertEqual(host.store.data["pending_orders"][0]["cancel_reason"], "buy_order_expired")
        self.assertEqual(host.store.available_cash(), 1000)

    def test_local_sell_reprices_next_session_without_new_sell_signal(self):
        host = self.host()
        quote = host.quote_cache["sh600000"]
        host.store.data["pending_orders"] = []
        host.store.data["lots"] = [dict(lot_id="held", code="sh600000", name="测试", qty=100,
               buy_price=10, actual_price=10, breakeven_price=10, buy_date="2026-08-31",
               buy_time="2026-08-31 10:00:00", currency="CNY", local_signal_id="buy-old")]
        order = host.store.add_pending_order("SELL", quote, 100, 10, "本地策略",
               metadata=dict(local_signal_id="sell-old", signal_confirmed_at="2026-08-31",
                             local_exit_reprice_sessions=1))
        order["created_at"] = "2026-09-01 14:00:00"
        with patch.object(sim, "load_trading_calendar", return_value={"markets": {}}):
            self.assertEqual(self.match(host), 1)
        self.assertEqual(order["status"], "FILLED")
        self.assertEqual(order["limit_price"], 8.5)
        self.assertEqual(len(order["repricing_history"]), 1)


if __name__ == "__main__":
    unittest.main()
