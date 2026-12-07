"""OMS events against a project-local ledger and real SQLite journal."""

from copy import deepcopy
import json
from pathlib import Path
import tempfile
from threading import Event as Barrier
from types import SimpleNamespace
import unittest

from trading_core.account import PortfolioLedger
from trading_core.engine import TradingEngine
from trading_core.models import Quote
from trading_core.storage import MarketDatabase


class FixtureLedger(PortfolioLedger):
    runtime = SimpleNamespace(today_str=lambda: "2026-10-09", now_str=lambda: "2026-10-09 10:00:00", money=lambda value, *_: str(value))

    def __init__(self, path, engine):
        self.path, self.engine = path, engine
        self.data = {"cash": 5000.0, "initial_cash": 5000.0, "lots": [], "trades": [],
                     "pending_orders": [], "watchlist": ["sh600000"], "board_lots": {"hk01810": 200}}
        self.engine.synchronize(self.data, initial=True)

    def save(self):
        temporary = self.path.with_suffix(".tmp")
        temporary.write_text(json.dumps(self.data), encoding="utf-8")
        temporary.replace(self.path)
        self.engine.synchronize(self.data)


class TradingEngineTests(unittest.TestCase):
    def setUp(self):
        root = Path(__file__).resolve().parents[1] / "build" / "trading-engine-tests"
        root.mkdir(parents=True, exist_ok=True)
        self.temp = tempfile.TemporaryDirectory(dir=root)
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.database = MarketDatabase(self.root / "market.sqlite3")
        self.engine = TradingEngine(self.database, interval=0.01)
        self.addCleanup(self.engine.close)
        self.store = FixtureLedger(self.root / "portfolio.json", self.engine)
        self.quote = Quote("sh600000", "fixture", 10, 0, 0, "10:00:00", "fixture", "CNY", "2026-10-09")

    def events(self, event_type):
        self.assertTrue(self.engine.flush(2))
        return [event for event in reversed(self.database.recent_events(1000)) if event["event_type"] == event_type]

    def test_published_payload_and_each_listener_receive_independent_snapshots(self):
        first_seen, second_seen = [], []
        def first(event):
            first_seen.append(deepcopy(event.data))
            event.data["details"]["qty"] = -1
        self.engine.register("order.changed", first)
        self.engine.register("order.changed", lambda event: second_seen.append(event.data))
        payload = {"id": "fixture", "details": {"qty": 100}}
        self.engine.publish("order.changed", payload)
        payload["details"]["qty"] = 999
        records = self.events("order.changed")
        self.assertEqual(records[-1]["data"]["details"]["qty"], 100)
        self.assertEqual(first_seen[0]["details"]["qty"], 100)
        self.assertEqual(second_seen[0]["details"]["qty"], 100)

    def test_repeated_saves_do_not_repeat_fills_and_reset_allows_same_trade_again(self):
        self.store.buy(self.quote, 100)
        self.store.save()
        self.store.save()
        self.assertEqual(len(self.events("trade.filled")), 1)
        # Clock/code/action/quantity intentionally identical after reset: these
        # are a new account lifetime, not duplicate deliveries of the old fill.
        self.store.reset(5000)
        self.store.buy(self.quote, 100)
        self.store.save()
        self.assertEqual(len(self.events("trade.filled")), 2)
        persisted = json.loads(self.store.path.read_text(encoding="utf-8"))
        self.assertEqual(persisted["cash"], 4000)
        self.assertEqual(len(persisted["trades"]), 1)

    def test_initial_historical_trades_are_not_replayed_as_new_fills(self):
        self.store.data["trades"] = [{"time": "yesterday", "code": "sh600000", "action": "BUY", "qty": 100}]
        self.engine.synchronize(self.store.data, initial=True)
        self.store.save()
        self.assertEqual(self.events("trade.filled"), [])

    def test_order_cash_freezing_amend_cancel_and_fill_match_committed_ledger(self):
        order = self.store.add_pending_order("BUY", self.quote, 100, 10, "fixture")
        account = self.events("account.changed")[-1]["data"]
        self.assertEqual(account["reserved_cash"], self.store.reserved_cash())
        self.assertEqual(account["available_cash"], self.store.available_cash())
        self.assertEqual(account["active_orders"][0]["id"], order["id"])
        self.store.update_pending_order(order_id=order["id"], qty=200)
        account = self.events("account.changed")[-1]["data"]
        self.assertEqual(account["reserved_cash"], 2000)
        self.store.cancel_pending_order(order["id"])
        account = self.events("account.changed")[-1]["data"]
        self.assertEqual(account["reserved_cash"], 0)
        self.assertEqual(account["available_cash"], 5000)
        order = self.store.add_pending_order("BUY", self.quote, 100, 10, "fixture")
        self.store.buy(self.quote, 100, pending_order_id=order["id"])
        account = self.events("account.changed")[-1]["data"]
        self.assertEqual(account["cash"], 4000)
        self.assertEqual(account["reserved_cash"], 0)
        self.assertEqual(account["lots"][0]["qty"], 100)
        self.assertEqual(self.events("order.changed")[-1]["data"]["status"], "FILLED")

    def test_sell_share_freezing_and_release_are_in_account_events(self):
        self.store.data["lots"] = [{"code": "sh600000", "qty": 1000, "buy_date": "2026-10-08", "buy_price": 8}]
        self.store.save()
        order = self.store.add_pending_order("SELL", self.quote, 200, 10, "fixture")
        account = self.events("account.changed")[-1]["data"]
        self.assertEqual(account["reserved_sell_qty"], {"sh600000": self.store.reserved_sell_qty("sh600000")})
        self.assertEqual(self.store.available_sell_qty("sh600000"), 800)
        self.store.cancel_pending_order(order["id"])
        self.assertEqual(self.events("account.changed")[-1]["data"]["reserved_sell_qty"], {})

    def test_reset_removes_old_order_projection(self):
        order = self.store.add_pending_order("BUY", self.quote, 100, 10, "fixture")
        self.store.reset(5000)
        self.assertEqual(self.events("order.removed")[-1]["data"]["id"], order["id"])
        account = self.events("account.changed")[-1]["data"]
        self.assertEqual(account["active_orders"], [])
        self.assertEqual(account["reserved_cash"], 0)

    def test_database_and_subscriber_exceptions_do_not_kill_worker(self):
        actual_append = self.database.append_event
        calls, observed = [], []
        def fail_once(event_type, data):
            if event_type == "trade.filled" and not calls:
                calls.append("failed")
                raise OSError("fixture journal failure")
            return actual_append(event_type, data)
        self.database.append_event = fail_once
        def bad_listener(event):
            raise RuntimeError("fixture observer failure")
        self.engine.register("trade.filled", bad_listener)
        self.engine.register("trade.filled", lambda event: observed.append(event.data["sequence"]))
        self.engine.publish("trade.filled", {"sequence": 1})
        self.engine.publish("trade.filled", {"sequence": 2})
        self.assertTrue(self.engine.flush(2))
        self.assertEqual(observed, [1, 2])
        self.assertTrue(self.engine.event_engine._thread.is_alive())
        self.assertEqual(self.events("trade.filled")[-1]["data"]["sequence"], 2)
        self.assertTrue(any("journal failure" in error for error in self.engine.errors))
        self.assertTrue(any("observer failure" in error for error in self.engine.errors))

    def test_close_timeout_preserves_accepted_work_and_rejects_late_publications(self):
        entered, release = Barrier(), Barrier()
        actual_append = self.database.append_event
        def blocked(event_type, data):
            if event_type == "order.changed":
                entered.set()
                if not release.wait(2):
                    raise RuntimeError("fixture release not received")
            return actual_append(event_type, data)
        self.database.append_event = blocked
        self.engine.publish("order.changed", {"id": "accepted"})
        self.assertTrue(entered.wait(1))
        try:
            self.assertFalse(self.engine.flush(0.01))
            self.assertFalse(self.engine.close(0.01))
            self.assertFalse(self.engine.publish("order.changed", {"id": "too late"}))
        finally:
            release.set()
        self.assertTrue(self.engine.close(2))
        self.assertTrue(self.engine.close(2))
        self.assertFalse(self.engine.event_engine._thread.is_alive())
        self.assertFalse(self.engine.event_engine._timer.is_alive())
        self.assertEqual([row["data"]["id"] for row in self.database.recent_events() if row["event_type"] == "order.changed"], ["accepted"])

    def test_handler_cannot_deadlock_flush_and_reserved_barrier_cannot_be_forged(self):
        self.engine.register("market.quote", lambda event: self.engine.flush(0.01))
        self.engine.publish("market.quote", {"code": "sh600000"})
        self.assertTrue(self.engine.flush(2))
        self.assertTrue(any("own handler" in error for error in self.engine.errors))
        with self.assertRaises(ValueError):
            self.engine.publish("engine.barrier", {"not": "a barrier"})
        self.assertTrue(self.engine.flush(2))


if __name__ == "__main__":
    unittest.main()
