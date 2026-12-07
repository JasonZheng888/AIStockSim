"""Independent live distribution checks; synthetic memory ledger only."""
from copy import deepcopy
import datetime as dt
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import StockTradingSim as sim
from live_corporate_actions import apply_known_distributions
from local_strategy_panel import LocalStrategyPanel
from trading_core.account import PortfolioLedger
from trading_core.order_engine import match_pending_orders


NOW = dt.datetime(2026, 5, 8, 10)


class FixedDateTime(dt.datetime):
    @classmethod
    def now(cls, tz=None):
        return NOW if tz is None else NOW.replace(tzinfo=tz)


def quote(price=70):
    return sim.Quote("sh688256", "寒武纪", price, 0, 0, "10:00:00", "synthetic", "CNY", "2026-05-08")


class MemoryLedger(PortfolioLedger):
    def __init__(self):
        self.runtime = SimpleNamespace(today_str=lambda: "2026-05-08",
                                       now_str=lambda: "2026-05-08 10:00:00")
        self.data = dict(cash=1000., lots=[dict(code="sh688256", qty=200, lot_id="old", buy_price=100.,
                          actual_price=100., breakeven_price=100., buy_date="2026-04-30",
                          buy_time="2026-04-30 10:05:00", structure_stop=90., stop_triggered=True)],
                         trades=[], pending_orders=[])
        self.save = Mock()


class LiveCorporateIndependentTests(unittest.TestCase):
    def test_unknown_actual_cost_stays_unknown_after_share_distribution(self):
        for representation in ("absent", None, ""):
            with self.subTest(representation=representation):
                store = MemoryLedger()
                if representation == "absent":
                    store.data["lots"][0].pop("actual_price")
                else:
                    store.data["lots"][0]["actual_price"] = representation
                self.assertFalse(store.positions()["sh688256"]["actual_cost_complete"])
                apply_known_distributions(store, "sh688256", "2026-05-08")
                self.assertEqual(store.data["lots"][0]["qty"], 298)
                self.assertFalse(store.positions()["sh688256"]["actual_cost_complete"])
                self.assertIsNone(store.positions()["sh688256"]["actual_avg_cost"])
                if representation == "absent":
                    self.assertNotIn("actual_price", store.data["lots"][0])
                else:
                    self.assertEqual(store.data["lots"][0]["actual_price"], representation)

    def test_missing_breakeven_uses_buy_cost_without_inventing_actual_cost(self):
        store = MemoryLedger()
        store.data["lots"][0].update(actual_price=None, breakeven_price=None)
        apply_known_distributions(store, "sh688256", "2026-05-08")
        lot = store.data["lots"][0]
        self.assertAlmostEqual(lot["buy_price"] * 298, 20000)
        self.assertAlmostEqual(lot["breakeven_price"] * 298, 19700)
        self.assertEqual(store.cash, 1300)
        self.assertIsNone(lot["actual_price"])

    def test_buy_date_is_required_canonical_and_failure_changes_nothing(self):
        for day in (None, "", "2026-5-7", "2026-05-07 10:05:00", "bad"):
            with self.subTest(day=day):
                store = MemoryLedger()
                store.data["lots"][0]["buy_date"] = day
                before = deepcopy(store.data)
                with self.assertRaises(ValueError):
                    apply_known_distributions(store, "sh688256", "2026-05-08")
                self.assertEqual(store.data, before)
                store.save.assert_not_called()
        store = MemoryLedger()
        store.data["lots"][0].pop("buy_date")
        before = deepcopy(store.data)
        with self.assertRaises(ValueError):
            apply_known_distributions(store, "sh688256", "2026-05-08")
        self.assertEqual(store.data, before)

    def test_original_date_t_plus_one_and_armed_stop_survive_distribution(self):
        store = MemoryLedger()
        store.data["lots"].append(dict(code="sh688256", qty=200, lot_id="today", buy_price=70.,
                                 actual_price=70., breakeven_price=70., buy_date="2026-05-08"))
        apply_known_distributions(store, "sh688256", "2026-05-08")
        position = store.positions()["sh688256"]
        self.assertEqual(position["qty"], 498)
        self.assertEqual(position["available"], 298)
        self.assertEqual(store.data["lots"][0]["buy_date"], "2026-04-30")
        self.assertEqual(store.data["lots"][0]["buy_time"], "2026-04-30 10:05:00")
        self.assertTrue(store.data["lots"][0]["stop_triggered"])
        self.assertAlmostEqual(store.data["lots"][0]["structure_stop"], 88.5 / 1.49)
        after = deepcopy(store.data)
        self.assertEqual(apply_known_distributions(store, "sh688256", "2026-05-08"), [])
        self.assertEqual(store.data, after)
        store.save.assert_called_once()

    def test_closed_zero_quantity_history_does_not_claim_entitlement_or_block_valid_lot(self):
        store = MemoryLedger()
        store.data["lots"].append(dict(code="sh688256", qty=0, buy_date="", actual_price=None))
        apply_known_distributions(store, "sh688256", "2026-05-08")
        self.assertEqual(store.data["lots"][0]["qty"], 298)
        self.assertEqual(store.data["lots"][1]["qty"], 0)
        self.assertEqual(store.cash, 1300)

    def test_virtual_reference_ratio_does_not_replace_actual_bonus_entitlement(self):
        store = MemoryLedger()
        store.data["lots"][0].update(code="sh688270", buy_date="2026-06-16")
        apply_known_distributions(store, "sh688270", "2026-06-17")
        lot = store.data["lots"][0]
        self.assertEqual(lot["qty"], 280)
        self.assertEqual(store.cash, 1000)
        self.assertAlmostEqual(lot["actual_price"] * 280, 20000)
        self.assertAlmostEqual(lot["structure_stop"], 90 / 1.3993)

    def test_invalid_prices_and_allocations_are_value_errors_and_atomic(self):
        for value in ("bad", float("inf"), -1):
            with self.subTest(value=value):
                store = MemoryLedger()
                store.data["lots"][0]["actual_price"] = value
                before = deepcopy(store.data)
                with self.assertRaises(ValueError):
                    apply_known_distributions(store, "sh688256", "2026-05-08")
                self.assertEqual(store.data, before)
                store.save.assert_not_called()
        store = MemoryLedger()
        store.data["pending_orders"] = [dict(code="sh688256", status="ACTIVE", action="SELL",
                                             created_at="2026-05-07 15:00:00", qty=200,
                                             limit_price=100., lot_allocations={"old": 100})]
        before = deepcopy(store.data)
        with self.assertRaises(ValueError):
            apply_known_distributions(store, "sh688256", "2026-05-08")
        self.assertEqual(store.data, before)
        store.save.assert_not_called()

    def test_save_failure_restores_original_in_memory_account(self):
        store = MemoryLedger()
        before = deepcopy(store.data)
        original = store.data
        store.save.side_effect = OSError("synthetic persistence failure")
        with self.assertRaisesRegex(ValueError, "保存失败"):
            apply_known_distributions(store, "sh688256", "2026-05-08")
        self.assertIs(store.data, original)
        self.assertEqual(store.data, before)

    def test_old_manual_buy_and_sell_orders_wait_for_unprocessed_distribution(self):
        for action, limit in (("BUY", 100), ("SELL", 50)):
            with self.subTest(action=action):
                store = MemoryLedger()
                store.data["cash"] = 50000
                store.data["pending_orders"] = [dict(id="manual-old", code="sh688256", action=action,
                                                     qty=200, limit_price=limit, status="ACTIVE",
                                                     created_at="2026-05-07 15:00:00")]
                before_lots = deepcopy(store.data["lots"])
                with patch.object(sim.dt, "datetime", FixedDateTime), patch.object(sim, "trading_time_error", return_value=None):
                    filled = match_pending_orders(store, {"sh688256": quote()}, lambda *a, **k: [], sim)
                self.assertEqual(filled, 0)
                self.assertEqual(store.data["pending_orders"][0]["status"], "ACTIVE")
                self.assertIn("除权", store.data["pending_orders"][0]["wait_reason"])
                self.assertEqual(store.data["lots"], before_lots)
                self.assertEqual(store.cash, 50000)

    def test_adjusted_manual_order_matches_current_raw_price_with_exact_new_shares(self):
        store = MemoryLedger()
        store.data["pending_orders"] = [dict(id="manual-old", code="sh688256", action="SELL", qty=200,
                                             limit_price=50., status="ACTIVE", created_at="2026-05-07 15:00:00",
                                             lot_allocations={"old": 200})]
        apply_known_distributions(store, "sh688256", "2026-05-08")
        with patch.object(sim.dt, "datetime", FixedDateTime), patch.object(sim, "trading_time_error", return_value=None):
            filled = match_pending_orders(store, {"sh688256": quote()}, lambda *a, **k: [], sim)
        self.assertEqual(filled, 1)
        self.assertEqual(store.data["trades"][0]["qty"], 298)
        self.assertEqual(store.data["trades"][0]["price"], 70)
        self.assertAlmostEqual(store.data["trades"][0]["profit"], 1160)
        self.assertAlmostEqual(store.cash, 22160)

    def test_direct_manual_sale_applies_entitlement_before_quantity_validation(self):
        store = MemoryLedger()
        host = SimpleNamespace(store=store, quote_cache={"sh688256": quote()},
                               risk_violations_for_order=Mock(return_value=[]), render_all=Mock())
        with patch.object(sim.dt, "datetime", FixedDateTime), patch.object(sim, "trading_time_error", return_value=None):
            error = sim.MainWindow.execute_order(host, "sell", code="sh688256", qty=298)
        self.assertIsNone(error)
        self.assertEqual(store.data["trades"][0]["qty"], 298)
        self.assertEqual(store.data["trades"][0]["price"], 70)
        self.assertAlmostEqual(store.cash, 22160)
        self.assertFalse(store.data["lots"])

    def test_direct_order_rejected_entitlement_and_mismatched_quote_leave_account_untouched(self):
        for mismatch in (False, True):
            with self.subTest(mismatch=mismatch):
                store = MemoryLedger()
                store.data["lots"][0]["buy_date"] = ""
                market = quote()
                if mismatch:
                    market.code = "sh688110"
                host = SimpleNamespace(store=store, quote_cache={"sh688256": market},
                                       risk_violations_for_order=Mock(return_value=[]), render_all=Mock())
                before = deepcopy(store.data)
                with patch.object(sim.dt, "datetime", FixedDateTime), patch.object(sim, "trading_time_error", return_value=None):
                    error = sim.MainWindow.execute_order(host, "sell", code="sh688256", qty=200)
                self.assertTrue(error)
                self.assertEqual(store.data, before)
                store.save.assert_not_called()
                host.render_all.assert_not_called()

    def test_zero_breakeven_is_real_cost_basis_not_missing_cost(self):
        store = MemoryLedger()
        store.data["lots"][0]["breakeven_price"] = 0.
        self.assertEqual(store.positions()["sh688256"]["base_cost_amount"], 0)
        trade = store.sell(quote(10), 200)
        self.assertEqual(trade["profit"], 2000)
        self.assertEqual(store.cash, 3000)

    def test_closing_guard_prevents_late_matching_or_stop_callback_from_mutating_account(self):
        store = MemoryLedger()
        host = SimpleNamespace(_closing=True, store=store, quote_cache={"sh688256": quote()},
                               risk_violations_for_order=Mock(return_value=[]))
        before = deepcopy(store.data)
        self.assertEqual(sim.MainWindow.try_execute_pending_orders(host), 0)
        panel = SimpleNamespace(host=host, refresh_rows=Mock())
        LocalStrategyPanel.on_quotes_refreshed(panel)
        self.assertEqual(store.data, before)
        store.save.assert_not_called()
        panel.refresh_rows.assert_not_called()

    def test_closing_guard_also_prevents_queued_manual_order_preflight(self):
        store = MemoryLedger()
        host = SimpleNamespace(_closing=True, store=store, quote_cache={"sh688256": quote()},
                               risk_violations_for_order=Mock(return_value=[]), render_all=Mock())
        before = deepcopy(store.data)
        for method in (sim.MainWindow.create_limit_order, sim.MainWindow.execute_order):
            with self.subTest(method=method.__name__):
                self.assertTrue(method(host, "sell", code="sh688256", qty=200))
                self.assertEqual(store.data, before)
                store.save.assert_not_called()
                host.render_all.assert_not_called()


if __name__ == "__main__":
    unittest.main()
