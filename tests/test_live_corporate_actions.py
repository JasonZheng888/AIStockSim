from copy import deepcopy
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

from live_corporate_actions import apply_known_distributions


class Store:
    def __init__(self):
        self.data = {'cash':1000.,'lots':[dict(code='sh688256',qty=200,buy_date='2026-04-30',
            buy_time='2026-04-30 10:05:00',buy_price=100.,actual_price=100.,breakeven_price=100.,
            structure_stop=90.,lot_id='one',local_signal_id='entry')], 'pending_orders':[], 'trades':[]}
        self.save=Mock()
    @property
    def cash(self): return self.data['cash']
    def set_cash(self,value): self.data['cash']=value


class LiveDistributionsTests(unittest.TestCase):
    def test_actual_entitlement_price_basis_and_idempotency(self):
        store=Store()
        self.assertEqual(apply_known_distributions(store,'sh688256','2026-05-08'),['2026-05-08'])
        lot=store.data['lots'][0]
        self.assertEqual(lot['qty'],298)
        self.assertEqual(store.cash,1300)
        self.assertAlmostEqual(lot['buy_price']*298,20000)
        self.assertAlmostEqual(lot['breakeven_price']*298,19700)
        self.assertAlmostEqual(lot['structure_stop'],88.5/1.49)
        self.assertEqual(lot['buy_time'],'2026-04-30 10:05:00')
        self.assertEqual(apply_known_distributions(store,'sh688256','2026-05-08'),[])
        store.save.assert_called_once()

    def test_old_sell_allocations_and_buy_fixed_quantity(self):
        store=Store()
        store.data['pending_orders']=[dict(code='sh688256',status='ACTIVE',created_at='2026-05-07 15:00:00',
            action=action,qty=200,limit_price=100.,lot_allocations={'one':200} if action=='SELL' else {})
            for action in ('BUY','SELL')]
        apply_known_distributions(store,'sh688256','2026-05-08')
        self.assertEqual([o['qty'] for o in store.data['pending_orders']],[200,298])
        self.assertEqual(store.data['pending_orders'][1]['lot_allocations'],{'one':298})

    def test_future_and_ex_day_new_lot_no_entitlement(self):
        store=Store()
        before=deepcopy(store.data)
        self.assertEqual(apply_known_distributions(store,'sh688256','2026-05-07'),[])
        self.assertEqual(store.data,before)
        store.data['lots'][0]['buy_date']='2026-05-08'
        apply_known_distributions(store,'sh688256','2026-05-08')
        self.assertEqual(store.data['lots'][0]['qty'],200)
        self.assertEqual(store.cash,1000)

    def test_post_ex_sale_and_fractional_allocation_reject_atomically(self):
        for fractional in (False,True):
            store=Store()
            if fractional:
                store.data['lots'][0]['qty']=201
            else:
                store.data['trades']=[dict(code='sh688256',action='SELL',time='2026-05-08 09:35:00')]
            before=deepcopy(store.data)
            with self.assertRaises(ValueError): apply_known_distributions(store,'sh688256','2026-05-08')
            self.assertEqual(store.data,before)
            store.save.assert_not_called()


if __name__=='__main__': unittest.main()
