"""Pure order-policy checks, with no Qt, account files, or market requests."""
from datetime import date
import unittest

from trading_core.matching import bar_limit_price, quote_limit_price, signal_confirmation_error
from trading_core.securities import (MAX_PENDING_PER_CODE, buy_quantity_rule, default_board_lot,
                                    is_sellable_on, is_tradable_security, normalize_code,
                                    parse_order_quantity, pending_limit_error, sell_quantity_rule,
                                    validate_lot_rule)


class SecuritiesRuleTests(unittest.TestCase):
    def test_symbol_normalization_keeps_mainland_and_hong_kong_identity(self):
        examples = {" SH 600000 ": "sh600000", "000001": "sz000001", "688001": "sh688001",
                    "430047": "bj430047", "01810": "hk01810", "HK00700": "hk00700",
                    "399001": "sz399001", "abc": None, "": None}
        for raw, expected in examples.items():
            with self.subTest(raw=raw):
                self.assertEqual(normalize_code(raw), expected)
        self.assertTrue(is_tradable_security("000001"))
        self.assertFalse(is_tradable_security("sh000001"))
        self.assertFalse(is_tradable_security("sz399001"))

    def test_share_quantity_never_silently_rounds(self):
        for value in ("201", 201, 201.0, "2.01e2"):
            self.assertEqual(parse_order_quantity(value), 201)
        # Decimal conversion avoids float rounding of exact integer input.
        self.assertEqual(parse_order_quantity("9007199254740993"), 9007199254740993)
        for value in (100.5, "100.00001", True, False, None, 0, -1, "nan", "inf"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                parse_order_quantity(value)

    def test_declared_stock_lot_rules_and_star_remainder(self):
        self.assertEqual(buy_quantity_rule("sh600000", 100)[:2], (100, 100))
        self.assertEqual(buy_quantity_rule("sh688001", 100)[:2], (200, 1))
        self.assertEqual(sell_quantity_rule("sh688001", 100, 199)[:2], (199, 199))
        self.assertEqual(sell_quantity_rule("sh688001", 100, 401)[:2], (200, 1))
        self.assertEqual(buy_quantity_rule("hk01810", 500)[:2], (500, 500))
        self.assertEqual(default_board_lot("hk01810"), 200)
        self.assertEqual(default_board_lot("hk01810", {"hk01810": 500}), 500)

    def test_invalid_lot_steps_are_rejected_before_modulo(self):
        self.assertEqual(validate_lot_rule(200, 1), (200, 1))
        for values in ((0, 100), (100, 0), (100, -1), (True, 1), (100, True),
                       (100.5, 1), (100, .5), (100, float("nan")), ("100", 100)):
            with self.subTest(values=values), self.assertRaises(ValueError):
                validate_lot_rule(*values)
        with self.assertRaises(ValueError):
            buy_quantity_rule("hk01810", 0)
        with self.assertRaises(ValueError):
            sell_quantity_rule("sh688001", 100, 99.5)

    def test_t_plus_one_hk_same_day_and_unknown_or_future_acquisition(self):
        self.assertFalse(is_sellable_on("sh600000", "2026-09-30", "2026-09-30"))
        self.assertTrue(is_sellable_on("sh600000", "2026-09-30", "2026-10-09"))
        self.assertTrue(is_sellable_on("hk01810", date(2026, 9, 30), date(2026, 9, 30)))
        for code in ("sh600000", "hk01810"):
            self.assertFalse(is_sellable_on(code, "2026-10-09", "2026-09-30"))
            self.assertFalse(is_sellable_on(code, "unknown", "2026-09-30"))

    def test_only_fixed_three_active_orders_limit(self):
        self.assertEqual(MAX_PENDING_PER_CODE, 3)
        self.assertIsNone(pending_limit_error("sh600000", 2))
        self.assertIn("最多 3", pending_limit_error("sh600000", 3))
        self.assertIn("最多 3", pending_limit_error("sh600000", 4))


class LimitMatchingTests(unittest.TestCase):
    def test_quote_execution_respects_limit_and_keeps_favorable_price(self):
        self.assertEqual(quote_limit_price("buy", 9, 10), 9)
        self.assertEqual(quote_limit_price("SELL", 11, 10), 11)
        self.assertEqual(quote_limit_price("b", 10, 10), 10)
        self.assertIsNone(quote_limit_price("buy", 11, 10))
        self.assertIsNone(quote_limit_price("sell", 9, 10))
        for side, price, limit in (("cancel", 10, 10), ("buy", 0, 10), ("sell", float("nan"), 10),
                                   ("buy", 10, float("inf")), ("sell", -1, 10), ("buy", True, 10)):
            self.assertIsNone(quote_limit_price(side, price, limit))

    def test_bar_gap_improvement_and_later_limit_touch(self):
        self.assertEqual(bar_limit_price("buy", 10, 9, 11, 8, 10, 100), 9)
        self.assertEqual(bar_limit_price("sell", 10, 11, 12, 9, 10, 100), 11)
        self.assertEqual(bar_limit_price("buy", 10, 12, 13, 9, 12, 100), 10)
        self.assertEqual(bar_limit_price("sell", 10, 8, 11, 7, 9, 100), 10)
        self.assertIsNone(bar_limit_price("buy", 7, 9, 11, 8, 10, 100))
        self.assertIsNone(bar_limit_price("sell", 12, 9, 11, 8, 10, 100))

    def test_open_phase_does_not_look_at_later_touch_and_intraday_stays_in_range(self):
        self.assertIsNone(bar_limit_price("buy", 10, 12, 13, 9, 12, 100, phase="open"))
        self.assertEqual(bar_limit_price("buy", 10, 12, 13, 9, 12, 100, phase="intraday"), 10)
        self.assertIsNone(bar_limit_price("buy", 12, 9, 11, 8, 10, 100, phase="intraday"))
        self.assertIsNone(bar_limit_price("sell", 7, 9, 11, 8, 10, 100, phase="intraday"))

    def test_no_volume_and_invalid_ohlc_never_fill(self):
        for volume in (0, -1, float("nan"), float("inf")):
            self.assertIsNone(bar_limit_price("buy", 10, 9, 11, 8, 10, volume))
        for opening, high, low, close in ((12, 11, 8, 10), (9, 11, 8, 12), (9, 8, 11, 10),
                                           (9, 11, 0, 10), (9, float("nan"), 8, 10)):
            self.assertIsNone(bar_limit_price("buy", 10, opening, high, low, close, 100))

    def test_signal_confirmations_wait_until_after_close_but_never_expire(self):
        for confirmed in ("2026-09-30", "2026-10-09", "", None, "bad-date"):
            self.assertIsNotNone(signal_confirmation_error(confirmed, "2026-09-30"))
        self.assertIsNone(signal_confirmation_error("2026-09-27", "2026-09-30"))
        self.assertIsNone(signal_confirmation_error("2020-01-01", "2026-09-30"))
        self.assertIsNone(signal_confirmation_error(None, "2026-09-30", protective=True))


if __name__ == "__main__":
    unittest.main()
