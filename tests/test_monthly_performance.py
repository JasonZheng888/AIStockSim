"""Monthly reporting must preserve a continuous cash/position account."""
import math
import calendar
import unittest

from scripts.monthly_performance import build_independent_account_cohort, build_performance_period


def result(curve, start="2025-10-01", end="2026-09-30", code="sh603986", initial=10000):
    return {"code": code, "requested_start": start, "requested_end": end, "interval": "60m",
            "mode": "first_second_third", "research_variant": "corrected",
            "assumptions": {"initial_cash": initial, "one_way_cost_bps": 15},
            "metrics": {"max_drawdown_pct": 10, "total_cost": 3},
            "counters": {"warmup_bars": 30}, "equity_curve": curve,
            "data_metadata": {"first_date": "2024-01-01", "last_date": "2026-09-30", "provider": "test"},
            "signals": [], "orders": [], "trades": [], "open_lots": []}


def point(stamp, equity, cash=5000, quantity=100, benchmark=None):
    return {"date": stamp, "equity": equity, "cash": cash, "quantity": quantity,
            "benchmark_equity": equity if benchmark is None else benchmark}


def twelve_points(initial=10000, monthly_growth=.01):
    stamps = ["2025-10-31", "2025-11-28", "2025-12-31", "2026-01-30", "2026-02-27", "2026-03-31",
              "2026-04-30", "2026-05-29", "2026-06-30", "2026-07-31", "2026-08-31", "2026-09-30"]
    return [point(stamp + " 15:00", initial * (1 + monthly_growth) ** (index + 1))
            for index, stamp in enumerate(stamps)]


class MonthlyPerformanceTests(unittest.TestCase):
    def test_months_use_continuous_equity_and_compound_without_resetting_cash(self):
        ledger = result([point("2025-12-30 15:00", 9900, cash=7900, quantity=200),
                         point("2026-01-30 15:00", 10890, cash=7890, quantity=200)],
                        start="2025-12-01", end="2026-01-31")
        summary = build_performance_period(ledger)
        self.assertAlmostEqual(summary["monthly_returns"][0]["return_pct"], -1)
        self.assertAlmostEqual(summary["monthly_returns"][1]["return_pct"], 10)
        self.assertAlmostEqual(summary["observed_return_pct"], 8.9)
        self.assertEqual(summary["monthly_returns"][1]["begin_equity"], 9900)
        self.assertEqual(summary["monthly_returns"][1]["cash"], 7890)
        self.assertEqual(summary["monthly_returns"][1]["quantity"], 200)
        self.assertTrue(summary["month_chain_reconciles"])

    def test_minute_month_uses_last_bar_not_first_bar_or_closed_trade_pnl(self):
        ledger = result([point("2025-10-31 10:30", 12000), point("2025-10-31 15:00", 9500)],
                        end="2025-10-31")
        summary = build_performance_period(ledger)
        self.assertAlmostEqual(summary["monthly_returns"][0]["return_pct"], -5)
        self.assertEqual(summary["monthly_returns"][0]["bars"], 2)
        self.assertEqual(summary["final_equity"], 9500)

    def test_short_hk_history_does_not_invent_ten_zero_months_or_a_year_return(self):
        ledger = result([point("2026-07-31 16:00", 10200), point("2026-08-31 16:00", 10100),
                         point("2026-09-30 16:00", 10300)], code="hk01810")
        ledger["data_metadata"]["first_date"] = "2026-07-10 10:00"
        summary = build_performance_period(ledger)
        self.assertEqual(summary["currency"], "HKD")
        self.assertIsNone(summary["full_window_return_pct"])
        self.assertIsNone(summary["annualized_return_pct"])
        self.assertEqual(len(summary["history_coverage"]["missing_months"]), 9)
        self.assertEqual(summary["monthly_returns"][9]["coverage_status"], "partial")
        self.assertTrue(all(month["return_pct"] is None for month in summary["monthly_returns"][:9]))
        self.assertAlmostEqual(summary["observed_return_pct"], 3)
        self.assertTrue(summary["month_chain_reconciles"])
        self.assertFalse(summary["yearly_summary"][0]["full_year_covered"])
        self.assertIsNone(summary["yearly_summary"][0]["return_pct"])

    def test_no_observation_month_and_following_gap_are_not_reported_as_monthly_profit(self):
        ledger = result([point("2025-10-31 15:00", 11000), point("2025-12-31 15:00", 12100)],
                        end="2025-12-31")
        summary = build_performance_period(ledger)
        november, december = summary["monthly_returns"][1:]
        self.assertIsNone(november["return_pct"])
        self.assertIsNone(december["return_pct"])
        self.assertTrue(december["spans_missing_months"])
        self.assertAlmostEqual(december["span_return_pct"], 10)
        self.assertIsNone(summary["full_window_return_pct"])
        self.assertTrue(summary["month_chain_reconciles"])

    def test_full_year_return_is_product_of_months_and_preserves_negative_year(self):
        summary = build_performance_period(result(twelve_points(monthly_growth=-.01)))
        expected = (.99 ** 12 - 1) * 100
        self.assertAlmostEqual(summary["full_window_return_pct"], expected)
        self.assertAlmostEqual(summary["yearly_summary"][0]["return_pct"], expected)
        self.assertTrue(summary["yearly_summary"][0]["full_year_covered"])
        self.assertFalse(summary["history_coverage"]["exchange_calendar_verified"])
        self.assertAlmostEqual(math.prod(1 + month["return_pct"] / 100 for month in summary["monthly_returns"]), .99 ** 12)

    def test_no_trading_flat_equity_is_zero_only_when_actual_observations_exist(self):
        summary = build_performance_period(result(twelve_points(monthly_growth=0)))
        self.assertEqual(summary["full_window_return_pct"], 0)
        self.assertTrue(all(month["return_pct"] == 0 for month in summary["monthly_returns"]))

    def test_two_year_summary_keeps_second_year_starting_equity_from_first_year(self):
        stamps = []
        year, month = 2024, 10
        for index in range(24):
            day = calendar.monthrange(year, month)[1]
            stamps.append(point(f"{year:04d}-{month:02d}-{day:02d} 15:00", 10000 * 1.1 ** ((index + 1) / 12)))
            year, month = year + (month == 12), month % 12 + 1
        summary = build_performance_period(result(stamps, start="2024-10-01"))
        self.assertAlmostEqual(summary["full_window_return_pct"], 21)
        self.assertEqual(len(summary["yearly_summary"]), 2)
        self.assertAlmostEqual(summary["yearly_summary"][0]["return_pct"], 10)
        self.assertAlmostEqual(summary["yearly_summary"][1]["return_pct"], 10)
        self.assertAlmostEqual(summary["monthly_returns"][12]["begin_equity"], 11000)

    def test_twelve_month_labels_ending_mid_month_do_not_claim_a_full_year(self):
        curve = twelve_points()
        curve[-1]["date"] = "2026-09-15 15:00"
        account = result(curve, end="2026-09-15")
        summary = build_performance_period(account)
        self.assertEqual(len(summary["monthly_returns"]), 12)
        self.assertIsNotNone(summary["full_window_return_pct"])
        self.assertFalse(summary["yearly_summary"][0]["full_year_covered"])
        self.assertIsNone(summary["yearly_summary"][0]["return_pct"])
        self.assertFalse(build_independent_account_cohort([account], [account["code"]])["full_year_window"])

    def test_empty_account_has_no_observed_return_and_no_year_claim(self):
        summary = build_performance_period(result([]))
        self.assertIsNone(summary["observed_return_pct"])
        self.assertIsNone(summary["full_window_return_pct"])
        self.assertIsNone(summary["month_chain_reconciles"])
        self.assertEqual(len(summary["history_coverage"]["missing_months"]), 12)

    def test_same_currency_cohort_sums_independent_equity_and_reconciles(self):
        codes = ["sh603986", "sh688270", "sh688110", "sz300308", "sh688256"]
        accounts = [result(twelve_points(initial=500000, monthly_growth=.01 * (index - 2)), code=code, initial=500000)
                    for index, code in enumerate(codes)]
        cohort = build_independent_account_cohort(accounts, codes)
        self.assertTrue(cohort["eligible"])
        self.assertEqual(cohort["initial_cash"], 2500000)
        self.assertAlmostEqual(cohort["final_equity"], sum(account["equity_curve"][-1]["equity"] for account in accounts))
        self.assertTrue(cohort["month_chain_reconciles"])
        self.assertEqual(cohort["account_model"], "independent_subaccounts")

    def test_incomplete_cohort_and_hk_currency_cannot_be_summed_into_year(self):
        accounts = [result(twelve_points(), code="sh603986"), result(twelve_points(), code="sh688270")]
        accounts[1]["data_metadata"]["first_date"] = "2026-01-01"
        incomplete = build_independent_account_cohort(accounts, ["sh603986", "sh688270"])
        self.assertFalse(incomplete["eligible"])
        self.assertNotIn("return_pct", incomplete)
        mixed = build_independent_account_cohort([result(twelve_points()), result(twelve_points(), code="hk01810")],
                                                ["sh603986", "hk01810"])
        self.assertFalse(mixed["eligible"])

    def test_cohort_rejects_different_cost_or_window(self):
        first, second = result(twelve_points()), result(twelve_points(), code="sh688270")
        second["assumptions"]["one_way_cost_bps"] = 30
        with self.assertRaises(ValueError):
            build_independent_account_cohort([first, second], ["sh603986", "sh688270"])


if __name__ == "__main__":
    unittest.main()
