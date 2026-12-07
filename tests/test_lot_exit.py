"""Lot-scoped exits with an in-memory ledger; no GUI or personal account files."""
from copy import deepcopy
import json
from types import SimpleNamespace
import unittest

from trading_core.account import PortfolioLedger
from trading_core.models import Quote


class MemoryLedger(PortfolioLedger):
    def __init__(self, lots=()):
        self.day = "2026-09-10"
        self.data = {"cash": 10000.0, "lots": list(lots), "trades": [], "pending_orders": [], "board_lots": {"hk01810": 200}}
        self.saved = []
        self.runtime = SimpleNamespace(today_str=lambda: self.day,
                                       now_str=lambda: self.day + " 10:00:00",
                                       money=lambda value, currency="CNY": f"{value:.2f}")

    def save(self):
        self.saved.append(deepcopy(self.data))


def lot(identity, quantity=100, *, code="sh600000", local=True, day="2026-09-01", price=10):
    value = {"lot_id": identity, "code": code, "qty": quantity, "buy_date": day,
             "buy_price": price, "breakeven_price": price, "actual_price": price, "currency": "CNY"}
    if local:
        value.update(local_signal_id="signal-" + identity, structure_stop=price - 1)
    return value


def quote(code="sh600000", price=11):
    return Quote(code, "测试", price, 0, 0, "10:00:00", "fixture", "HKD" if code.startswith("hk") else "CNY")


def stop(ledger, targets, quantity=100, *, code="sh600000"):
    return ledger.add_pending_order("SELL", quote(code), quantity, 11, "fixture",
                                    metadata={"local_signal_id": "stop-event", "target_lot_ids": targets})


class LotExitTests(unittest.TestCase):
    def test_legacy_ids_added_once_preserving_original_fields(self):
        old = lot("unused")
        old.pop("lot_id")
        old["unrelated_metadata"] = {"kept": 1}
        ledger = MemoryLedger([old, lot("same"), lot("same")])
        before = deepcopy(old)
        ledger.ensure_lot_ids()
        ids = [item["lot_id"] for item in ledger.data["lots"]]
        self.assertEqual(len(set(ids)), 3)
        self.assertEqual({key: value for key, value in old.items() if key != "lot_id"}, before)
        self.assertEqual(len(ledger.saved), 1)
        ledger.ensure_lot_ids()
        self.assertEqual(ids, [item["lot_id"] for item in ledger.data["lots"]])
        self.assertEqual(len(ledger.saved), 1)

    def test_same_second_buys_get_distinct_ids_on_first_save(self):
        ledger = MemoryLedger()
        ledger.buy(quote(price=10), 100)
        ledger.buy(quote(price=10), 100)
        self.assertNotEqual(ledger.data["lots"][0]["lot_id"], ledger.data["lots"][1]["lot_id"])
        self.assertTrue(ledger.saved[0]["lots"][0]["lot_id"])

    def test_targeted_exit_does_not_consume_earlier_or_later_addition(self):
        ledger = MemoryLedger([lot("manual", local=False), lot("low-stop"), lot("high-stop", price=12)])
        targets = ["high-stop"]
        order = stop(ledger, targets)
        targets.append("low-stop")
        ledger.data["lots"].append(lot("later", price=15))
        self.assertEqual(order["target_lot_ids"], ["high-stop"])
        self.assertEqual(order["lot_allocations"], {"high-stop": 100})
        trade = ledger.sell(quote(price=11), 100, pending_order_id=order["id"])
        self.assertEqual([item["lot_id"] for item in ledger.data["lots"]], ["manual", "low-stop", "later"])
        self.assertEqual(trade["profit"], -100)
        self.assertEqual(order["status"], "FILLED")
        self.assertEqual(ledger.cash, 11100)

    def test_disjoint_orders_and_direct_sale_preserve_exact_reservations(self):
        ledger = MemoryLedger([lot("A"), lot("B"), lot("C", local=False)])
        a, b = stop(ledger, ["A"]), stop(ledger, ["B"])
        self.assertEqual(ledger.available_sell_qty("sh600000", local_only=True), 0)
        self.assertEqual(ledger.available_sell_qty("sh600000"), 100)
        self.assertEqual(ledger.available_sell_qty("sh600000", lot_ids=["A"], own_order=a), 100)
        ledger.sell(quote(), 100)
        self.assertEqual([item["lot_id"] for item in ledger.data["lots"]], ["A", "B"])
        ledger.sell(quote(), 100, pending_order_id=b["id"])
        self.assertEqual([item["lot_id"] for item in ledger.data["lots"]], ["A"])
        ledger.sell(quote(), 100, pending_order_id=a["id"])
        self.assertEqual(ledger.data["lots"], [])

    def test_overlapping_target_sets_allocate_shares_once(self):
        ledger = MemoryLedger([lot("A", 200), lot("B", 100)])
        broad, narrow = stop(ledger, ["A", "B"], 200), stop(ledger, ["B"], 100)
        self.assertEqual(broad["lot_allocations"], {"A": 200})
        self.assertEqual(narrow["lot_allocations"], {"B": 100})
        ledger.sell(quote(), 100, pending_order_id=narrow["id"])
        ledger.sell(quote(), 200, pending_order_id=broad["id"])
        self.assertEqual(ledger.positions(), {})

    def test_two_orders_share_one_lot_without_stealing_each_other(self):
        ledger = MemoryLedger([lot("A", 300)])
        first, second = stop(ledger, ["A"]), stop(ledger, ["A"])
        ledger.sell(quote(), 100)
        ledger.sell(quote(), 100, pending_order_id=second["id"])
        ledger.sell(quote(), 100, pending_order_id=first["id"])
        self.assertEqual(ledger.positions(), {})
        self.assertEqual(ledger.cash, 13300)

    def test_amend_releases_own_freeze_but_never_expands_target_range(self):
        ledger = MemoryLedger([lot("A", 300), lot("B", 1000)])
        own, other = stop(ledger, ["A"]), stop(ledger, ["A"])
        ledger.update_pending_order(order_id=own["id"], qty=200)
        self.assertEqual(own["lot_allocations"], {"A": 200})
        before = deepcopy(ledger.data)
        with self.assertRaises(ValueError):
            ledger.update_pending_order(order_id=own["id"], qty=300)
        self.assertEqual(ledger.data, before)
        ledger.cancel_pending_order(other["id"])
        ledger.update_pending_order(order_id=own["id"], qty=300)
        self.assertEqual(own["lot_allocations"], {"A": 300})
        self.assertEqual(own["target_lot_ids"], ["A"])

    def test_cancel_releases_only_its_batch(self):
        ledger = MemoryLedger([lot("A"), lot("B")])
        a, b = stop(ledger, ["A"]), stop(ledger, ["B"])
        ledger.cancel_pending_order(a["id"])
        self.assertEqual(ledger.available_sell_qty("sh600000", lot_ids=["A"]), 100)
        self.assertEqual(ledger.available_sell_qty("sh600000", lot_ids=["B"]), 0)

    def test_t_plus_one_and_hong_kong_same_day_are_respected(self):
        cn = MemoryLedger([lot("today", day="2026-09-10")])
        before = deepcopy(cn.data)
        with self.assertRaises(ValueError):
            stop(cn, ["today"])
        self.assertEqual(cn.data, before)
        cn.day = "2026-09-11"
        self.assertEqual(stop(cn, ["today"])["lot_allocations"], {"today": 100})
        hk = MemoryLedger([lot("today", 200, code="hk01810", day="2026-09-10")])
        order = stop(hk, ["today"], 200, code="hk01810")
        hk.sell(quote("hk01810"), 200, pending_order_id=order["id"])
        self.assertEqual(hk.positions(), {})

    def test_legacy_generic_reservation_conservatively_consumes_target_capacity(self):
        ledger = MemoryLedger([lot("manual", 500, local=False), lot("A")])
        ledger.data["pending_orders"] = [{"id": "legacy", "code": "sh600000", "action": "SELL", "qty": 100, "status": "ACTIVE"}]
        self.assertEqual(ledger.available_sell_qty("sh600000", lot_ids=["A"]), 0)
        with self.assertRaises(ValueError):
            stop(ledger, ["A"])
        self.assertEqual(ledger.available_sell_qty("sh600000"), 500)
        self.assertEqual(ledger.available_sell_qty("sh600000", lot_ids=["A"], own_order="legacy"), 100)

    def test_new_generic_reservation_uses_fifo_and_does_not_overfreeze_local_batch(self):
        ledger = MemoryLedger([lot("manual", local=False), lot("A")])
        generic = ledger.add_pending_order("SELL", quote(), 100, 11, "manual")
        self.assertEqual(generic["lot_allocations"], {"manual": 100})
        self.assertEqual(ledger.available_sell_qty("sh600000", lot_ids=["A"]), 100)
        own = stop(ledger, ["A"])
        ledger.sell(quote(), 100, pending_order_id=own["id"])
        ledger.sell(quote(), 100, pending_order_id=generic["id"])
        self.assertEqual(ledger.positions(), {})

    def test_invalid_target_input_rejected_without_mutation(self):
        ledger = MemoryLedger([lot("A"), lot("manual", local=False), lot("foreign", code="sz000001")])
        before = deepcopy(ledger.data)
        for targets in ([], "A", ["A", "A"], [None], ["missing"], ["manual"], ["foreign"]):
            with self.subTest(targets=targets), self.assertRaises(ValueError):
                stop(ledger, targets)
            self.assertEqual(ledger.data, before)
        self.assertFalse(ledger.saved)

    def test_missing_allocated_lot_does_not_redirect_into_new_purchase(self):
        ledger = MemoryLedger([lot("A")])
        order = stop(ledger, ["A"])
        ledger.data["lots"] = [lot("new", 1000)]
        before = deepcopy(ledger.data)
        with self.assertRaises(ValueError):
            ledger.sell(quote(), 100, pending_order_id=order["id"])
        self.assertEqual(ledger.data, before)

    def test_json_roundtrip_preserves_scope_and_freezes(self):
        ledger = MemoryLedger([lot("A"), lot("B")])
        order = stop(ledger, ["B"])
        recovered = MemoryLedger()
        recovered.data = json.loads(json.dumps(ledger.data))
        self.assertEqual(recovered.available_sell_qty("sh600000", lot_ids=["B"]), 0)
        recovered.sell(quote(), 100, pending_order_id=order["id"])
        self.assertEqual([item["lot_id"] for item in recovered.data["lots"]], ["A"])

    def test_failed_sale_calculation_is_atomic(self):
        ledger = MemoryLedger([lot("A"), lot("B")])
        ledger.data["lots"][1]["breakeven_price"] = "bad-cost"
        before = deepcopy(ledger.data)
        with self.assertRaises(ValueError):
            ledger.sell(quote(), 200)
        self.assertEqual(ledger.data, before)

    def test_pending_fill_cannot_silently_change_quantity(self):
        ledger = MemoryLedger([lot("A", 300)])
        order = stop(ledger, ["A"], 200)
        before = deepcopy(ledger.data)
        with self.assertRaises(ValueError):
            ledger.sell(quote(), 100, pending_order_id=order["id"])
        self.assertEqual(ledger.data, before)


if __name__ == "__main__":
    unittest.main()
