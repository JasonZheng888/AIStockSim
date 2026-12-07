from types import SimpleNamespace
import unittest

import StockTradingSim as sim
from local_strategy_panel import structure_observation, structure_overview


class StrategyParityTests(unittest.TestCase):
    def test_family_enablement_uses_existing_independent_settings(self):
        store = sim.PortfolioStore.__new__(sim.PortfolioStore)
        store.data = store._default()
        host = SimpleNamespace(store=store)
        host.active_strategy_definitions = lambda: sim.MainWindow.active_strategy_definitions(host)

        for enabled, expected_families in (
            (["chan_daily"], {"chanlun"}),
            (["canslim_radar"], {"canslim"}),
            (["chan_daily", "canslim_radar"], {"chanlun", "canslim"}),
        ):
            with self.subTest(enabled=enabled):
                store.data["strategy_settings"]["enabled_ids"] = enabled
                pack = sim.MainWindow.strategy_pack_context(host)
                self.assertEqual(pack["enabled_ids"], enabled)
                self.assertEqual({item["id"] for item in pack["families"] if item["enabled"]},
                                 expected_families)
                self.assertEqual({strategy for item in pack["families"] for strategy in item["strategy_ids"]},
                                 set(sim.STRATEGY_LIBRARY_BY_ID))

    def test_current_observation_and_previous_confirmation_remain_separate(self):
        analysis = {
            "status": "observing",
            "structures": {"centers": [{"low": 9.0, "high": 12.0, "confirmed_date": "2026-10-22 10:00",
                                        "state": "awaiting_pullback_up"}]},
            "pending_candidates": [{"kind": "third_buy", "candidate_confirmed_date": "2026-10-26 13:30",
                                    "stop_price": 12.25}],
        }
        bar = {"date": "2026-10-26 14:00", "close": 13.0}
        row = {
            "code": "sh688820", "name": "示例", "interval": "30m", "last_bar": bar["date"],
            "structure_summary": structure_observation(analysis, bar, "30m"),
            "status": "confirmed", "signal": "buy", "kind": "second_buy",
            "confirmed_date": "2026-10-23 14:00", "stop_price": 8.0,
            "stage": "已确认 / 执行受限", "eligible": False,
        }
        view = structure_overview(row)
        self.assertEqual(view["model"], "chan_minute_stroke_proxy_v2")
        self.assertEqual(view["center"]["location"], "中枢上方")
        self.assertEqual(view["state"], "observation")
        self.assertEqual(view["observation"]["observed_at"], "2026-10-26 13:30")
        self.assertEqual(view["confirmed"]["confirmed_at"], "2026-10-23 14:00")
        self.assertFalse(view["confirmed"]["on_latest_bar"])
        self.assertEqual(view["invalidation"]["price"], 12.25)
        self.assertEqual(view["invalidation"]["applies_to"], "未确认候选")
        self.assertFalse(view["eligible"])

        newest = structure_overview({**row, "confirmed_date": bar["date"]})
        self.assertEqual(newest["state"], "confirmed")
        self.assertEqual(newest["invalidation"]["price"], 8.0)

    def test_lot_protection_trigger_does_not_create_structure_confirmation(self):
        view = structure_overview({
            "code": "sh688820", "name": "示例", "interval": "1d",
            "status": "confirmed", "signal": "sell", "pattern": "结构失效退出",
            "confirmed_date": "2026-10-26", "last_bar": "2026-10-26", "stop_price": 9.0,
        })
        self.assertEqual(view["state"], "protection_triggered")
        self.assertIsNone(view["confirmed"])
        self.assertEqual(view["invalidation"]["price"], 9.0)


if __name__ == "__main__":
    unittest.main()
