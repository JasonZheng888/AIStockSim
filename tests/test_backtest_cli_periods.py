"""CLI integration of raw5m execution and explicitly selected model. No network."""
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
import contextlib,io,json,unittest

from scripts import run_strategy_backtest as cli
from strategy_backtest import run_backtest

PROJECT=Path(__file__).resolve().parents[1]
CODE='sh600000'

def rows5():
    return [{'code':CODE,'date':f'2026-10-08 {m//60:02}:{m%60:02}','interval':'5m','timestamp_semantics':'bar_end',
             'open':100.,'close':100.,'high':101.,'low':99.,'volume':1000.,'amount':100000.}
            for m in range(575,606,5)]

def synthetic_native(prefix,mode,confirmation='legacy'):
    event={'signal':'buy','kind':'third_buy','signal_id':'synthetic-cli','confirmed_date':'2026-10-08 10:00',
           'pivot_date':'2026-10-08 09:35','reference_price':100.,'stop_price':90.}
    return {'status':'confirmed','signal':'buy' if prefix[-1]['date']==event['confirmed_date'] else 'wait','reason':'synthetic isolated CLI fixture',
            'signals':[event] if prefix[-1]['date']==event['confirmed_date'] else [],
            'signal_history':[event],'center_history':[]}

class BacktestCliTests(unittest.TestCase):
    def call(self,rows,interval='5m',extra=(),metadata=None,analyzer=None):
        with TemporaryDirectory(dir=PROJECT/'build',prefix='cli-period-test-') as folder:
            root=Path(folder);data=root/'data';output=root/'out';data.mkdir()
            meta={'symbol':CODE,'name':'测试证券','interval':interval,'adjustment':'none','first_date':rows[0]['date'],'last_date':rows[-1]['date'],'quality':{}}
            if metadata:meta.update(metadata)
            (data/'manifest.json').write_text(json.dumps({'symbols':{CODE:meta}}),encoding='utf-8')
            (data/f'{CODE}.json').write_text(json.dumps({'metadata':meta,'klines':rows}),encoding='utf-8')
            args=['cli','--data',str(data),'--output',str(output),'--symbols',CODE,'--modes','third_buy','--costs','15',
                  '--start','2026-10-08','--end','2026-10-08','--interval',interval,*extra]
            with patch('sys.argv',args),patch('requests.Session.request',side_effect=AssertionError('No network')),contextlib.redirect_stdout(io.StringIO()):
                if analyzer:
                    with patch('chan_strategy.analyze_chan',side_effect=analyzer):cli.main()
                else:cli.main()
            result=json.loads((output/f'{CODE}-third_buy-15bp.json').read_text(encoding='utf-8'))
            manifest=json.loads((output/'manifest.json').read_text(encoding='utf-8'))
            page=(output/'策略回测报告.html').read_text(encoding='utf-8')
            return result,manifest,page

    def test_30m_signal_runs_next_raw5m_bar_and_report_labels_both_periods(self):
        rows=rows5()
        result,manifest,page=self.call(rows,interval='30m',metadata={'interval':'5m'},
            extra=('--execution-interval','5m','--confirmation','retest','--entry-policy','validated'),analyzer=synthetic_native)
        self.assertEqual(result['signal_interval'],'30m');self.assertEqual(result['execution_interval'],'5m')
        self.assertEqual(result['interval'],'5m')
        self.assertEqual(result['orders'][0]['created_date'],'2026-10-08 10:00')
        self.assertEqual(result['orders'][0]['fill_date'],'2026-10-08 10:05')
        self.assertIn('30 分钟信号 / 5 分钟执行',page)
        self.assertIn('笔结构代理',page);self.assertIn('sh600000 测试证券',page)
        self.assertEqual(manifest['symbols'][CODE]['signal_bars'],1)

    def test_default_same_preserves_original30m_ledger(self):
        rows=[{**rows5()[0],'date':'2026-10-08 10:00','interval':'30m'},
              {**rows5()[0],'date':'2026-10-08 10:30','interval':'30m'}]
        result,manifest,page=self.call(rows,interval='30m',analyzer=synthetic_native)
        expected=run_backtest(rows,CODE,'third_buy',start='2026-10-08',end='2026-10-08',interval='30m',
                              signal_fn=lambda prefix,mode:synthetic_native(prefix,mode),cost_bps=15)
        self.assertEqual(result['orders'],expected['orders']);self.assertEqual(result['metrics'],expected['metrics'])
        self.assertEqual(result['execution_interval'],'30m')
        self.assertEqual(manifest['settings']['execution_interval_request'],'same')

    def test_old30m_data_cannot_be_relabelled_as5m_execution(self):
        rows=[{**rows5()[0],'date':'2026-10-08 10:00','interval':'30m'}]
        with self.assertRaisesRegex(ValueError,'requires metadata.interval=5m'):
            self.call(rows,interval='30m',extra=('--execution-interval','5m'))

    def test_qfq5m_cannot_claim_raw_unified_execution(self):
        with self.assertRaisesRegex(ValueError,'explicitly raw'):
            self.call(rows5(),metadata={'adjustment':'qfq'},extra=('--execution-interval','5m'))

    def test_recursive_selection_records_actual_confirmation_scope_and_labels(self):
        result,manifest,page=self.call(rows5(),extra=('--execution-interval','5m','--model','recursive_completed_subset'))
        self.assertEqual(result['model'],'recursive_completed_subset')
        self.assertEqual(result['assumptions']['confirmation'],'completed_lower_type')
        self.assertEqual(result['assumptions']['ledger_confirmation'],'retest')
        self.assertTrue(result['assumptions']['model_scope'])
        self.assertEqual(manifest['settings']['model'],'recursive_completed_subset')
        self.assertIn('已完成走势递归研究子集',page)
        self.assertIn('completed_lower_type',page)

    def test_recursive_partition_selection_is_recorded_in_diagnostics_and_report(self):
        for policy, scope in (("first_completed_return", "first_completed_return_partition_subset"),
                              ("preserve_trend", "directional_reversal_completion_subset")):
            with self.subTest(policy=policy):
                result, manifest, page = self.call(rows5(), extra=("--execution-interval", "5m", "--model",
                    "recursive_completed_subset", "--completion-policy", policy))
                self.assertEqual(manifest["settings"]["completion_policy"], policy)
                self.assertEqual(result["assumptions"]["completion_policy"], policy)
                self.assertEqual(result["assumptions"]["model_scope"], scope)
                self.assertEqual(result["strategy_diagnostics"]["completion_policy"], policy)
                self.assertIn(cli.COMPLETION_LABELS[policy], page)

    def test_native_journal_only_exposes_confirmed_time_and_returns_copies(self):
        event={'kind':'third_buy','confirmed_date':'2026-10-08 10:30','reference_price':100,'pivot_date':'2026-10-08 09:35'}
        fn=cli.native_journal_signal_fn({'signal_history':[event],'center_history':[{'confirmed_date':'2026-10-08 10:30'}]},
                                      [{'date':'2026-10-08 10:00'},{'date':'2026-10-08 10:30'}])
        self.assertEqual(fn([{'date':'2026-10-08 10:00'}],'third_buy')['signals'],[])
        first=fn([{'date':'2026-10-08 10:30'}],'third_buy')
        first['signals'][0]['reference_price']=999
        self.assertEqual(fn([{'date':'2026-10-08 10:30'}],'third_buy')['signals'][0]['reference_price'],100)

if __name__=='__main__':unittest.main()
