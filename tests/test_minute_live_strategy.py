"""Minute live execution regressions. No personal store/network/account IO."""
import datetime as dt
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock,patch
from PySide6.QtCore import Qt

import StockTradingSim as sim
from local_strategy_panel import LocalStrategyPanel
from local_strategy_runtime import (intraday_stop_observation,execution_bars_after,
                                    pending_lot_distributions)
from minute_signal_worker import (aggregate_signal_bars,build_minute_snapshot,
                                  stable_minute_event,MinuteSignalWorker)
from trading_core.models import IntradayPoint
from trading_core.providers import QuoteService
from trading_core.matching import signal_confirmation_error
from trading_core.order_engine import match_pending_orders
from tests.test_local_strategy_runtime import memory_store,CALENDAR,market_quote,bar

NOW=dt.datetime(2026,10,8,10,6)
class Clock(dt.datetime):
    @classmethod
    def now(cls,tz=None):return NOW if tz is None else NOW.replace(tzinfo=tz)

def minute(stamp,code='sh600000',price=10,volume=10):
    return {'code':code,'date':stamp,'open':price,'high':price+1,'low':price-1,'close':price,
            'volume':volume,'amount':0,'interval':'5m','duration_minutes':5,'timestamp_semantics':'bar_end','price_basis':'raw'}

def history(code='sh600000',dates=('2026-09-28','2026-09-29','2026-09-30','2026-10-08'),price=10):
    return [minute(day+' '+f'{n//60:02}:{n%60:02}',code,price) for day in dates for n in (*range(575,691,5),*range(785,901,5))]

def local_lot(**kw):return {'code':'sh600000','qty':100,'buy_price':10,'buy_date':'2026-10-08','buy_time':'2026-10-08 10:00:00','structure_stop':9.5,'local_signal_id':'entry',**kw}
def point(stamp='2026-10-08 10:04',code='sh600000',low=9,**kw):return IntradayPoint(code,stamp,10,10,100,10,'isolated raw fixture',low=low,high=11,**kw)

class StopObservationTests(unittest.TestCase):
    def test_recovered_quote_still_reveals_after_entry_completed_low(self):
        evidence=intraday_stop_observation(local_lot(),'sh600000',[point()],NOW)
        self.assertEqual(evidence['low'],9)
        self.assertEqual(evidence['kind'],'completed_minute_low')
        self.assertIn('never this historical',evidence['execution_policy'])

    def test_entry_before_low_is_required_even_with_one_minute_labels(self):
        for entry in ('2026-10-08 10:05:00','2026-10-08 10:03:01'):
            self.assertIsNone(intraday_stop_observation(local_lot(buy_time=entry),'sh600000',[point()],NOW))
        self.assertIsNotNone(intraday_stop_observation(local_lot(buy_time='2026-10-08 10:03:00'),'sh600000',[point()],NOW))

    def test_legacy_date_only_lot_excludes_whole_entry_day(self):
        lot=local_lot();lot.pop('buy_time')
        self.assertIsNone(intraday_stop_observation(lot,'sh600000',[point()],NOW))
        lot['buy_date']='2026-09-30'
        self.assertIsNotNone(intraday_stop_observation(lot,'sh600000',[point()],NOW))

    def test_time_only_old_day_wrong_code_future_unclosed_and_adjusted_fail(self):
        bad=[point('10:04'),point('2026-09-30 10:04'),point(code='sh600001'),
             point('2026-10-08 10:06'),point('2026-10-08 10:10'),point(price_basis='qfq'),point('2026-10-08 12:15')]
        for p in bad:self.assertIsNone(intraday_stop_observation(local_lot(),'sh600000',[p],NOW))
        zero=point();zero.volume=0
        self.assertIsNone(intraday_stop_observation(local_lot(),'sh600000',[zero],NOW))

    def test_known_unadjusted_exdate_position_is_blocked_until_account_token(self):
        lot=local_lot(code='sh688110',buy_date='2026-10-09',buy_time='2026-10-09 10:00:00',structure_stop=100)
        self.assertTrue(pending_lot_distributions(lot,'sh688110','2026-10-12'))
        self.assertEqual(pending_lot_distributions(lot,'sh688110','2026-10-12',['2026-10-12']),[])
        p=point('2026-10-12 10:04',code='sh688110')
        self.assertIsNone(intraday_stop_observation(lot,'sh688110',[p],dt.datetime(2026,10,12,10,6)))

    def test_provider_keeps_true_low_high_instead_of_close_substitution(self):
        service=QuoteService.__new__(QuoteService)
        service.session=Mock();service.session.get.return_value.json.return_value={'data':{'trends':['2026-10-08 10:04,10,10,11,9,100,1000,10']}}
        rows=service._fetch_intraday_points('sh600000')
        self.assertEqual((rows[0].low,rows[0].high,rows[0].price),(9,11,10))

class MinuteSnapshotTests(unittest.TestCase):
    def test_completed_aggregation_does_not_join_lunch_or_missing_bars(self):
        rows=history(dates=('2026-10-08',))
        aggregated=aggregate_signal_bars(rows,'sh600000','60m')
        self.assertEqual([r['date'][-5:] for r in aggregated],['10:30','11:30','14:00','15:00'])
        partial=[r for r in rows if r['date']<='2026-10-08 10:05']
        self.assertEqual([r['date'][-5:] for r in aggregate_signal_bars(partial,'sh600000','30m')],['10:00'])
        broken=[r for r in rows if not r['date'].endswith('09:50')]
        self.assertNotIn('2026-10-08 10:00',[r['date'] for r in aggregate_signal_bars(broken,'sh600000','30m')])

    def test_hk_60_has_disclosed_completed_short_morning_tail(self):
        rows=[minute('2026-10-08 '+f'{n//60:02}:{n%60:02}','hk01810') for n in (*range(575,721,5),*range(785,961,5))]
        tail=next(r for r in aggregate_signal_bars(rows,'hk01810','60m') if r['date'].endswith('12:00'))
        self.assertTrue(tail['partial_session_bar']);self.assertEqual(tail['duration_minutes'],30)

    def test_snapshot_filters_future_and_does_not_emit_old_history_event(self):
        rows=history()
        fetch=Mock(return_value=(rows,{'provider':'Sina','adjustment':'none','code':'sh600000'}))
        response={'signal':'wait','signals':[],'signal_history':[{'signal':'buy','kind':'third_buy','confirmed_date':'2026-09-30 15:00'}]}
        with patch('minute_signal_worker.analyze_chan',return_value=response):
            snap=build_minute_snapshot('sh600000','5m','first_second_third',NOW,fetcher=fetch)
        self.assertEqual(snap['last_bar'],'2026-10-08 10:05')
        self.assertEqual(snap['analysis']['signals'],[])
        self.assertTrue(all(r['date']<='2026-10-08 10:05' for r in snap['raw_execution_rows']))

    def test_signal_prices_correct_known_exdate_and_raw_reference(self):
        old=history('sh688110',('2026-10-08','2026-10-09'),100)
        newer=history('sh688110',('2026-10-12',),(100-.5966)/1.49)
        # Constant raw ranges for a clear affine check.
        for r in old+newer:r['open']=r['high']=r['low']=r['close']
        now=dt.datetime(2026,10,12,10,1)
        def analyze(rows,**kw):
            return {'signal':'buy','signals':[{'signal':'buy','kind':'third_buy','confirmed_date':rows[-1]['date'],
                                              'reference_price':rows[-1]['close'],'stop_price':99}]}
        with patch('minute_signal_worker.analyze_chan',side_effect=analyze):
            snap=build_minute_snapshot('sh688110','5m','first_second_third',now,fetcher=lambda *a,**kw:(old+newer,{'provider':'Sina','adjustment':'none'}))
        self.assertAlmostEqual(snap['signal_rows'][-1]['close'],100)
        event=snap['analysis']['signals'][0]
        self.assertAlmostEqual(event['reference_price'],(100-.5966)/1.49)
        self.assertAlmostEqual(event['stop_price'],(99-.5966)/1.49)

    def test_identity_survives_rolling_window_internal_index_changes(self):
        base={'kind':'third_buy','confirmed_date':'2026-10-08 10:00'}
        a=stable_minute_event({**base,'signal_id':'center2'},'sh600000','5m')
        b=stable_minute_event({**base,'signal_id':'center200'},'sh600000','5m')
        self.assertEqual(a['dispatch_identity'],b['dispatch_identity'])

    def test_first_snapshot_does_not_dispatch_previous_day_last_bar(self):
        rows=history(dates=('2026-09-29','2026-09-30'))
        response={'signal':'buy','signals':[{'signal':'buy','kind':'third_buy','confirmed_date':'2026-09-30 15:00','reference_price':10,'stop_price':8}]}
        with patch('minute_signal_worker.analyze_chan',return_value=response):
            snap=build_minute_snapshot('sh600000','5m','first_second_third',dt.datetime(2026,10,8,9,31),fetcher=lambda *a,**kw:(rows,{'provider':'Sina','adjustment':'none'}))
        self.assertEqual(snap['analysis']['signals'],[])

    def test_real_qthread_runs_fetch_and_analysis_off_main_thread(self):
        caller=threading.get_ident();workers=[];completed=[]
        def build(*a,**kw):workers.append(threading.get_ident());return {'code':a[0]}
        worker=MinuteSignalWorker(['sh600000'],'5m','first_second_third',NOW)
        worker.completed.connect(completed.append,Qt.DirectConnection)
        with patch('minute_signal_worker.build_minute_snapshot',side_effect=build):
            worker.start();self.assertTrue(worker.wait(2000))
        self.assertNotEqual(workers,[caller]);self.assertEqual(len(completed),1)

class MinuteExecutionTests(unittest.TestCase):
    def runtime(self):
        return SimpleNamespace(now_str=lambda:NOW.isoformat(sep=' ',timespec='seconds'),
            quote_freshness_error=lambda quote,now:None,trading_time_error=lambda code:None,
            load_trading_calendar=lambda:CALENDAR)
    def order(self,**kw):return {'id':'isolated','code':'sh600000','action':'BUY','qty':100,'limit_price':9,'status':'ACTIVE',
        'created_at':'2026-10-08 10:00:01','local_signal_id':'sh600000:5m:third_buy@2026-10-08 10:00',
        'signal_confirmed_at':'2026-10-08 10:00','structure_stop':8,'local_interval':'5m','local_buy_ttl_bars':2,**kw}
    def run_match(self,order,rows,quote=None):
        store=memory_store();store.data['pending_orders']=[order]
        store.buy=Mock();store.sell=Mock()
        with patch('trading_core.order_engine.dt.datetime',Clock):
            count=match_pending_orders(store,{'sh600000':quote or market_quote(now=NOW)},lambda *a,**kw:[],self.runtime(),minute_history_by_code={'sh600000':rows})
        return store,count

    def test_minute_confirmation_same_day_allowed_only_later_quote(self):
        self.assertIsNone(signal_confirmation_error('2026-10-08 10:00',NOW,interval='5m'))
        self.assertIsNotNone(signal_confirmation_error('2026-10-08 10:00',dt.datetime(2026,10,8,10),interval='5m'))
        self.assertIsNotNone(signal_confirmation_error('2026-10-08',NOW.date()))
        order=self.order(limit_price=11)
        store,count=self.run_match(order,[],market_quote(now=dt.datetime(2026,10,8,9,59)))
        self.assertEqual(count,0);self.assertFalse(store.buy.called)
        store,count=self.run_match(self.order(limit_price=11),[],market_quote(code='sh600001',now=NOW))
        self.assertEqual(count,0);self.assertFalse(store.buy.called)

    def test_ttl_two_positive_completed_bars_skips_zero_and_future(self):
        order=self.order();rows=[minute('2026-10-08 10:05'),minute('2026-10-08 10:10',volume=0),minute('2026-10-08 10:15')]
        global NOW
        previous=NOW
        try:
            NOW=dt.datetime(2026,10,8,10,11)
            self.assertEqual(self.run_match(order,rows)[1],0);self.assertEqual(order['status'],'ACTIVE')
            NOW=dt.datetime(2026,10,8,10,15)
            self.run_match(order,rows);self.assertEqual(order['cancel_reason'],'buy_order_expired')
        finally:NOW=previous

    def test_lunch_never_advances_execution_clock(self):
        rows=[minute('2026-10-08 11:30'),minute('2026-10-08 13:05',volume=0)]
        elapsed=execution_bars_after(rows,'sh600000','2026-10-08 11:25:01',dt.datetime(2026,10,8,13,6))
        self.assertEqual(len(elapsed),1)

    def test_sell_reprice_uses_new_fresh_quote_not_historical_bar_stop(self):
        order=self.order(action='SELL',limit_price=12,local_exit_reprice_bars=1)
        store,count=self.run_match(order,[minute('2026-10-08 10:05')],market_quote(price=10,now=NOW))
        self.assertEqual(count,1);self.assertEqual(order['limit_price'],10)
        self.assertTrue(store.sell.called);self.assertEqual(order['repricing_history'][0]['new_limit'],10)

    def test_interval_change_never_reuses_another_period_snapshot(self):
        store=memory_store();store.is_strategy_enabled=Mock(return_value=True)
        host=SimpleNamespace(store=store,quote_cache={'sh600000':market_quote(now=NOW)},risk_violations_for_order=Mock(return_value=[]))
        panel=SimpleNamespace(host=host,mode=SimpleNamespace(currentData=lambda:'first_second_third'),interval=SimpleNamespace(currentData=lambda:'30m'),
            _minute_snapshots={'sh600000':{'interval':'5m','mode':'first_second_third','analysis':{'signals':[{'signal':'buy','confirmed_date':'2026-10-08 10:05','reference_price':10,'stop_price':8}]}}})
        row=LocalStrategyPanel._candidate(panel,'sh600000',NOW,CALENDAR)
        self.assertEqual(row['signal'],'wait');self.assertFalse(row['eligible'])

    def test_delayed_history_cannot_claim_current_buy_window_is_valid(self):
        store=memory_store();store.is_strategy_enabled=Mock(return_value=True)
        now=dt.datetime(2026,10,8,10,16)
        host=SimpleNamespace(store=store,quote_cache={'sh600000':market_quote(now=now)},risk_violations_for_order=Mock(return_value=[]))
        panel=SimpleNamespace(host=host,mode=SimpleNamespace(currentData=lambda:'first_second_third'),interval=SimpleNamespace(currentData=lambda:'5m'),
            _minute_snapshots={'sh600000':{'interval':'5m','mode':'first_second_third','bars':100,'last_bar':'2026-10-08 10:00',
                'raw_execution_rows':[minute('2026-10-08 10:00')],
                'analysis':{'signals':[{'signal':'buy','kind':'third_buy','signal_id':'third_buy@2026-10-08 10:00','confirmed_date':'2026-10-08 10:00','reference_price':10,'stop_price':8}]}}})
        with patch.object(sim,'trading_time_error',return_value=None):
            row=LocalStrategyPanel._candidate(panel,'sh600000',now,CALENDAR)
        self.assertFalse(row['eligible']);self.assertIn('最新5分钟执行观测尚未到达',row['reason'])

    def test_intraday_low_persists_t1_recovery_restart_and_dispatch_once(self):
        global NOW
        saved_now=NOW
        store=memory_store();store.data['lots']=[local_lot()];store.is_strategy_enabled=Mock(return_value=True)
        host=SimpleNamespace(store=store,quote_cache={'sh600000':market_quote(price=10,now=NOW)},
            intraday_cache={'sh600000':[point()]},daily_kline_dicts=Mock(return_value=[bar('2026-09-30')]),
            risk_violations_for_order=Mock(return_value=[]),strategy_enabled=Mock(return_value=True),try_execute_pending_orders=Mock(),status=SimpleNamespace(setText=Mock()))
        def make_panel(automatic):
            p=SimpleNamespace(host=host,mode=SimpleNamespace(currentData=lambda:'first_second_third'),_analysis_cache={},
                              automatic=SimpleNamespace(isChecked=lambda:automatic),rows=[])
            p._calendar=lambda:CALENDAR
            p._candidate=lambda code,now,cal:LocalStrategyPanel._candidate(p,code,now,cal)
            p._submit=lambda row,**kw:LocalStrategyPanel._submit(p,row,**kw)
            p.refresh_rows=lambda:setattr(p,'rows',[p._candidate('sh600000',NOW,CALENDAR)])
            return p
        try:
            with patch.object(sim.dt,'datetime',Clock),patch.object(sim,'today_str',side_effect=lambda:NOW.date().isoformat()),patch.object(sim,'trading_time_error',return_value=None),patch('local_strategy_panel.analyze_chan',return_value={'signal':'wait'}):
                panel=make_panel(False);LocalStrategyPanel.on_quotes_refreshed(panel)
                self.assertTrue(store.data['lots'][0]['stop_triggered']);self.assertEqual(store.data['pending_orders'],[])
                NOW=dt.datetime(2026,10,9,10,6);host.quote_cache['sh600000']=market_quote(price=10.5,now=NOW)
                restarted=make_panel(True)
                LocalStrategyPanel.on_quotes_refreshed(restarted);LocalStrategyPanel.on_quotes_refreshed(restarted)
                self.assertEqual(len(store.data['pending_orders']),1)
                order=store.data['pending_orders'][0]
                self.assertEqual(order['limit_price'],10.5)
                self.assertNotEqual(order['limit_price'],store.data['lots'][0]['structure_stop'])
        finally:NOW=saved_now

if __name__=='__main__':unittest.main()
