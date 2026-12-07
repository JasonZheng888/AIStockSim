"""The actual worker must pass continuous signals and raw corporate fills."""
from pathlib import Path
from tempfile import TemporaryDirectory
import json
import unittest
from unittest.mock import patch

from PySide6.QtWidgets import QApplication
from strategy_backtest_ui import BacktestWorker
from corporate_action_catalog import KNOWN_ACTIONS


class CorporateWorkerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def replay(self, adjustment, explicit=None):
        price = 98.5 / 1.49
        rows = [dict(date=stamp, open=p, high=p+1, low=p-1, close=p, volume=1000, amount=p*1000)
                for stamp,p in [('2026-05-06 14:55',100.),('2026-05-07 09:35',100.),('2026-05-08 09:35',price)]]
        observed = []
        def signal(prefix, mode, *, confirmation='retest'):
            observed.append(prefix[-1]['close'])
            event = dict(signal='buy', kind='third_buy', signal_id='worker-test',
                         confirmed_date=prefix[0]['date'], reference_price=100., stop_price=90.)
            return dict(status='fixture', signals=[event] if len(prefix)==1 else [], signal_history=[event])
        with TemporaryDirectory(dir=Path(__file__).resolve().parents[1]/'build', prefix='corporate-worker-') as folder:
            output = []
            worker = BacktestWorker({'sh688256':[]}, 'third_buy', Path(folder), interval='5m',
                start='2026-05-06', end='2026-05-08', costs_bps=[15],
                minute_fetcher=lambda *args,**kwargs:(rows,dict(provider='fixture',adjustment=adjustment)),
                corporate_actions_by_code=explicit)
            worker.completed.connect(lambda p,e:output.append((p,e)))
            with patch('strategy_backtest_ui.analyze_chan', side_effect=signal), \
                 patch('requests.Session.request', side_effect=AssertionError('No network allowed')):
                worker.run()
            path, error = output[0]
            manifest = json.loads((Path(path).parent/'manifest.json').read_text(encoding='utf-8'))
            results = [json.loads((Path(path).parent/name).read_text(encoding='utf-8')) for name in manifest['result_files']]
            return results, manifest, error, observed, Path(path).read_text(encoding='utf-8')

    def test_unified_five_minute_execution_refuses_qfq_even_without_explicit_actions(self):
        results, manifest, error, observed, _html = self.replay('qfq')
        self.assertTrue(error)
        self.assertEqual(results, [])
        self.assertEqual(observed, [])
        self.assertIn('原价5分钟', manifest['errors'][0]['error'])

    def test_raw_minute_worker_applies_actual_entitlement_and_continuous_signals(self):
        results, manifest, error, observed, report = self.replay('none')
        self.assertFalse(error)
        result = results[0]
        self.assertEqual(result['open_lots'][0]['quantity'],298)
        self.assertEqual(result['open_lots'][0]['cash_dividends_received'],300)
        self.assertEqual(result['open_lots'][0]['entry_value'],20000)
        self.assertAlmostEqual(observed[-1],100)
        self.assertFalse(any(event.get('action')=='sell' for event in result['events']))
        self.assertIn('分红送转与价格口径',report)
        self.assertIn('寒武纪',report)

    def test_qfq_with_explicit_actions_is_rejected_before_signal_or_order(self):
        results, manifest, error, observed, report = self.replay('qfq',{'sh688256':KNOWN_ACTIONS['sh688256']})
        self.assertTrue(error)
        self.assertEqual(results,[])
        self.assertEqual(observed,[])
        self.assertEqual(manifest['errors'][0]['stage'],'corporate_actions')
        self.assertIn('不能叠加',manifest['errors'][0]['error'])


if __name__ == '__main__':
    unittest.main()
