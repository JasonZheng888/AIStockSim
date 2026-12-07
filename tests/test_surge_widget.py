import unittest
from unittest.mock import patch

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication

from StockWidget import FloatLabel, UP_COLOR


ROWS = [
    ["sh688110", "东芯股份", "90.12", "+3.08", "+3.54%", "", "", "", "", "", "", "14:09", {"k": (1, 2, 3, 1, 1)}],
    ["sh603986", "兆易创新", "87.50", "+0.10", "+0.11%", "", "", "", "", "", "", "14:09", {"k": (1, 2, 3, 1, 1)}],
]
ALERT = {"active": True, "tooltip": "急拉 14:09 · +2.56% · 24.95×\n参照 科创50 +0.04%"}


class SurgeWidgetTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication(["surge-watch-tests"])

    def make_watch(self, **columns):
        cfg = {"surge_alerts_enabled": True, "time_visible": False, **columns}
        with patch.object(FloatLabel, "_register_hotkey"), patch.object(FloatLabel, "_refresh_from_function"):
            watch = FloatLabel(cfg)
        watch.timer.stop()
        watch._keep_top_timer.stop()
        self.addCleanup(watch.deleteLater)
        return watch

    def test_alert_adds_tooltip_and_dot_without_moving_or_resizing(self):
        watch = self.make_watch(name_visible=True, price_visible=True, default_color=True)
        watch._project_columns(ROWS, [{"delta": 1}, {"delta": 1}])
        before = watch.geometry()
        slot = watch.model.index(0, 0).data(Qt.DecorationRole)
        self.assertEqual(slot.toImage().pixelColor(9, 9).alpha(), 0)

        alerts = [{"delta": 1, "surge_alert": ALERT}, {"delta": 1}]
        watch._project_columns(ROWS, alerts)
        name = watch.model.index(0, 0)
        price = watch.model.index(0, 1)
        self.assertEqual(name.data(), "东芯股份")
        self.assertEqual(price.data(Qt.ToolTipRole), ALERT["tooltip"])
        self.assertEqual(price.data(Qt.ForegroundRole), UP_COLOR)
        self.assertGreater(name.data(Qt.DecorationRole).toImage().pixelColor(9, 9).alpha(), 200)
        self.assertIsNone(watch.model.index(1, 0).data(Qt.ToolTipRole))
        self.assertEqual(watch.geometry(), before)
        self.assertEqual(ROWS[0][1], "东芯股份")
        self.assertEqual(alerts[0], {"delta": 1, "surge_alert": ALERT})

    def test_hidden_name_uses_price_and_disable_clears_stale_details(self):
        watch = self.make_watch(price_visible=True, change_pct_visible=True, fg="#aabbcc")
        watch._project_columns(ROWS, [{"surge_alert": ALERT}, {}])
        self.assertEqual(watch.model.headerData(0, Qt.Horizontal), "现价")
        price = watch.model.index(0, 0)
        self.assertEqual(price.data(Qt.ForegroundRole).name(), "#aabbcc")
        self.assertIsNotNone(price.data(Qt.DecorationRole))
        watch.set_surge_alerts_enabled(False)
        self.assertIsNone(watch.model.index(0, 0).data(Qt.DecorationRole))
        self.assertIsNone(watch.model.index(0, 0).data(Qt.ToolTipRole))
        self.assertFalse(watch.current_config()["surge_alerts_enabled"])

    def test_only_kline_keeps_marker_and_original_candle(self):
        watch = self.make_watch(kline_visible=True)
        watch._project_columns(ROWS, [{"surge_alert": ALERT}, {}])
        index = watch.model.index(0, 0)
        self.assertEqual(index.data(Qt.UserRole), (1, 2, 3, 1, 1))
        self.assertEqual(index.data(Qt.ToolTipRole), ALERT["tooltip"])
        self.assertIsNotNone(index.data(Qt.DecorationRole))


if __name__ == "__main__":
    unittest.main()
