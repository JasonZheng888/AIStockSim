"""Book-derived completion, range separation and recursive information tests."""
from copy import deepcopy
from datetime import date, timedelta
import random
import unittest

from chan_movements import analyze_completed_movements, base_segments_as_units
from chan_recursive import recursive_signals, analyze_recursive_chan


def units(prices, *, level=-1, same_known=False):
    start = date(2025, 1, 1)
    result=[]
    for i,(a,b) in enumerate(zip(prices,prices[1:])):
        result.append(dict(id=f'synthetic-{level}-{i}',index=i,level=level,
            kind='precision_segment' if level==-1 else 'consolidation',direction='up' if b>a else 'down',
            start_price=a,end_price=b,low=min(a,b),high=max(a,b),
            start_date=(start+timedelta(days=2*i)).isoformat(),end_date=(start+timedelta(days=2*i+2)).isoformat(),
            confirmed_date=(start+timedelta(days=2*len(prices)+1 if same_known else 2*i+3)).isoformat(),
            completed=True,status='confirmed_as_observed',components=[f'external-{i}'],
            centers=[] if level==-1 else [dict(id=f'synthetic-complete-center-{i}',explicit_external_fixture=True)],
            evidence=dict(synthetic=True,completion_rule='synthetic_external_complete')))
    return result


class CompletedMovementTests(unittest.TestCase):
    def test_three_complete_components_only_create_center_not_complete_type(self):
        result=analyze_completed_movements(units([10,20,12,18]),level=0)
        self.assertEqual(result['completed'],[])
        self.assertEqual(len(result['centers']),1)
        self.assertEqual((result['centers'][0]['ZD'],result['centers'][0]['ZG']),(12,18))
        self.assertTrue(result['pending']['unfinished_is_not_upper_input'])

    def test_pending_lower_cannot_be_filtered_out_across_middle(self):
        source=units([10,20,12,18,11,13,9,10])
        source[3]['completed']=False
        with self.assertRaisesRegex(ValueError,'unfinished intermediate'):
            analyze_completed_movements(source,level=0)
        tail=units([10,20,12,18]);tail[-1]['completed']=False
        result=analyze_completed_movements(tail,level=0)
        self.assertFalse(result['centers']);self.assertFalse(result['completed'])

    def test_physical_discontinuities_never_become_centers(self):
        for key in ('index','start_date','start_price'):
            with self.subTest(key=key):
                source=units([10,20,12,18]);source[1][key]=99 if key!='start_date' else '2025-01-08'
                with self.assertRaises(ValueError):analyze_completed_movements(source,level=0)

    def test_completion_contains_center_body_and_external_confirmation(self):
        source=units([10,20,12,18,11,11.5]);old=deepcopy(source)
        result=analyze_completed_movements(source,level=0)
        move=result['completed'][0]
        self.assertEqual(move['end_price'],18)
        self.assertEqual(move['end_date'],source[2]['end_date'])
        self.assertEqual(move['components'],[u['id'] for u in source[:3]])
        self.assertEqual((move['low'],move['high']),(10,20))
        self.assertEqual(move['confirmed_date'],source[4]['confirmed_date'])
        self.assertGreater(move['confirmed_date'],max(move['component_confirmations']))
        self.assertEqual(source,old)

    def test_disjoint_core_and_whole_ranges_support_completed_trend(self):
        result=analyze_completed_movements(units([10,20,12,18,16,30,25,28,26,32,15,17]),level=0)
        trend=next(m for m in result['completed'] if m['kind']=='trend')
        self.assertEqual(trend['direction'],'up')
        self.assertLess(trend['centers'][0]['range_high'],trend['centers'][1]['range_low'])
        self.assertEqual(trend['end_price'],32)
        self.assertEqual(trend['completion_evidence']['rule'],'opposite_departure_and_first_completed_return_outside')

    def test_disjoint_core_but_overlapping_waves_are_expansion_not_trend(self):
        result=analyze_completed_movements(units([10,30,12,18,16,32,25,28,26,34,15,17]),level=0)
        self.assertTrue(result['expansion_history'])
        self.assertFalse(any(m['kind']=='trend' for m in result['completed']))
        self.assertTrue(all(e['candidate_parent_level']==1 for e in result['expansion_history']))
        parent=analyze_completed_movements(result['completed'],level=1)
        self.assertFalse(parent['centers'])

    def test_shared_extension_is_pending_and_does_not_add_independent_center(self):
        # Lessons18/20: this proposed second centre shares lower unit5 with
        # the first centre's observed extension. Sealing the old body at4
        # would exclude its own component; failed partition cannot append it.
        for sign in (1,-1):
            prices=[10,20,12,18,16,32,16,28,26]
            if sign<0:prices=[50-p for p in prices]
            source=units(prices);old=deepcopy(source)
            result=analyze_completed_movements(source,level=0)
            self.assertEqual(len(result['centers']),1)
            self.assertFalse(result['completed'])
            pending=result['pending']['expansion_partition']
            self.assertEqual(pending['shared_component_indices'],[5])
            self.assertFalse(pending['independent_center_confirmed'])
            self.assertEqual(result['pending']['center_ids'],[result['centers'][0]['id']])
            self.assertEqual(result['centers'][0]['component_indices'],[0,1,2])
            self.assertIn(5,result['centers'][0]['extension_indices'])
            self.assertEqual(source,old)

    def test_fresh_disjoint_ownership_can_resolve_pending_without_repainting(self):
        for sign in (1,-1):
            prices=[10,20,12,18,16,32,16,28,26,30,27,34,31,33,24,25,22]
            if sign<0:prices=[60-p for p in prices]
            source=units(prices);full=analyze_completed_movements(source,level=0)
            self.assertTrue(full['completed'])
            self.assertTrue(any(e['event']=='center_partition_pending' for e in full['expansion_history']))
            self.assertTrue(any(c['component_indices']==[7,8,9] for c in full['centers']))
            for movement in full['completed']:
                owned=set()
                for center in movement['centers']:
                    members=set(center['component_indices']+center['extension_indices'])
                    self.assertFalse(owned & members)
                    owned.update(members)
                    self.assertLessEqual(max(members),movement['component_indices'][-1])
            for n in range(1,len(source)+1):
                prefix=analyze_completed_movements(source[:n],level=0)
                for field in ('movement_history','center_history','retest_history','expansion_history'):
                    self.assertEqual(prefix[field],[e for e in full[field] if e['confirmed_date']<=source[n-1]['confirmed_date']])
                self.assertEqual(prefix['completed'],[m for m in full['completed'] if m['confirmed_date']<=source[n-1]['confirmed_date']])

    def test_elapsed_and_nine_flat_components_do_not_automatically_upgrade(self):
        source=units([10,20,12,18,13,17,13.5,16.5,14,16,14.5,15.5])
        result=analyze_completed_movements(source,level=0)
        self.assertFalse(result['completed']);self.assertFalse(result['expansion_history'])
        self.assertFalse(analyze_completed_movements(result['completed'],level=1)['centers'])

    def test_complete_events_equal_every_prefix_and_tied_info_is_preserved(self):
        paths=[[10,20,12,18,11,11.5],[10,20,12,18,16,30,25,28,26,32,15,17],
               [10,30,12,18,16,32,25,28,26,34,15,17]]
        for prices in paths:
            source=units(prices);full=analyze_completed_movements(source,level=0)
            for n in range(1,len(source)+1):
                prefix=analyze_completed_movements(source[:n],level=0)
                for field in ('movement_history','center_history','retest_history','expansion_history'):
                    self.assertEqual(prefix[field],[e for e in full[field] if e['confirmed_date']<=source[n-1]['confirmed_date']])
            tied=analyze_completed_movements(units(prices,same_known=True),level=0)
            self.assertEqual(len(tied['completed']),len(full['completed']))

    def test_unknown_precision_type_cannot_masquerade_as_completed_higher_type(self):
        with self.assertRaisesRegex(ValueError,'immediately lower'):
            analyze_completed_movements(units([10,20,12,18]),level=1)
        source=units([10,20,12,18],level=0);source[1]['centers']=[]
        with self.assertRaisesRegex(ValueError,'containing centres'):
            analyze_completed_movements(source,level=1)

    def test_completed_lower_type_cannot_own_a_center_outside_its_body(self):
        source=units([10,20,12,18],level=0)
        source[0]['centers'][0]['end_date']=source[1]['end_date']
        with self.assertRaisesRegex(ValueError,"owned centre"):
            analyze_completed_movements(source,level=1)

    def test_real_producer_supplies_higher_center_only_from_complete_lower_types(self):
        rng=random.Random(71);prices=[100]
        for i in range(240):prices.append(max(10,prices[-1]+(1 if i%2==0 else -1)*rng.randint(2,25)))
        lower=analyze_completed_movements(units(prices),level=0)
        self.assertGreaterEqual(len(lower['completed']),3)
        higher=analyze_completed_movements(lower['completed'],level=1)
        self.assertTrue(higher['centers'])
        byid={m['id']:m for m in lower['completed']}
        for center in higher['centers']:
            self.assertEqual(len(center['component_ids']),3)
            for identity in center['component_ids']:
                child=byid[identity]
                self.assertTrue(child['completed']);self.assertTrue(child['centers'])
                self.assertLessEqual(child['confirmed_date'],center['confirmed_date'])

    def test_l0_atoms_are_never_executable_trade_signals(self):
        result=analyze_completed_movements(units([10,20,12,18,11,11.5]),level=0)
        self.assertFalse(recursive_signals(result,units([10,20,12,18,11,11.5]),[])['signal_history'])

    def test_completed_A_C_trend_divergence_has_prior_center_and_new_whole_extreme(self):
        source=units([30,20,25,21,24,15,18,16,17,12],level=0)
        for u in source:u['strength']=dict(positive_area=10,negative_area=10)
        source[-1]['strength']['negative_area']=3
        result=analyze_completed_movements(source,level=1)
        proof=next(e['evidence'] for e in result['divergence_history'] if e['evidence']['classification']=='trend')
        self.assertTrue(proof['completed_comparable_types'])
        self.assertEqual(proof['A']['id'],source[4]['id'])
        self.assertEqual(proof['C']['id'],source[8]['id'])
        self.assertTrue(proof['previous_center'])
        self.assertLess(proof['C']['low'],min(proof['A']['low'],proof['B']['range_low']))
        self.assertFalse(proof['zero_axis_gate'])

    def test_endpoint_new_low_without_whole_A_new_extreme_is_not_divergence(self):
        source=units([30,20,25,21,24,15,18,16,17,12],level=0)
        for u in source:u['strength']=dict(positive_area=10,negative_area=10)
        source[4]['low']=10
        source[-1]['strength']['negative_area']=3
        result=analyze_completed_movements(source,level=1)
        self.assertFalse(result['divergence_history'])

    def test_weak_second_buy_below_first_is_structurally_allowed(self):
        lower=units([15,10,15,9],level=0)
        a=deepcopy(lower[0]);a.update(id='external-A',index=-1,low=8,high=20,direction='down')
        c=lower[0]
        center=dict(id='verified-B',ZD=12,ZG=14)
        divergence=dict(classification='trend',direction='down',completed_comparable_types=True,
                        A=a,C=c,B=center,previous_center=dict(id='verified-before-A'))
        level=dict(level=1,divergence_history=[dict(confirmed_date=c['confirmed_date'],evidence=divergence)],retest_history=[])
        prices=[15,13,10,11,15,12,9,10.5]
        bars=[dict(date=(date(2025,1,1)+timedelta(days=i)).isoformat(),open=p,high=p+.1,low=p-.1,close=p) for i,p in enumerate(prices)]
        result=recursive_signals(level,lower,bars)
        second=next(e for e in result['signal_history'] if e['kind']=='second_buy')
        self.assertEqual(second['stop_price'],9)
        self.assertEqual(second['second_point_strength'],'weak_below_first')
        self.assertEqual(second['confirmed_date'],lower[2]['confirmed_date'])
        self.assertTrue(second['evidence']['first_return_consumed'])

    def test_known_invalidation_after_physical_end_is_not_revived(self):
        lower=units([15,10,15,9],level=0);c=lower[0]
        proof=dict(classification='trend',direction='down',completed_comparable_types=True,A=c,C=c,B={},previous_center={})
        level=dict(level=1,divergence_history=[dict(confirmed_date=c['confirmed_date'],evidence=proof)],retest_history=[])
        prices=[15,13,10,9,15,12,9,10.5]
        bars=[dict(date=(date(2025,1,1)+timedelta(days=i)).isoformat(),open=p,high=p+.1,low=p-.1,close=p) for i,p in enumerate(prices)]
        result=recursive_signals(level,lower,bars)
        self.assertFalse(any(e['kind']=='first_buy' for e in result['signal_history']))
        self.assertTrue(any(e['status']=='candidate_invalidated' for e in result['confirmation_history']))

    def test_invalid_input_and_signal_floor_are_safe(self):
        self.assertEqual(analyze_recursive_chan([],signal_level=0)['status'],'data_error')
        self.assertEqual(analyze_recursive_chan([dict(date='bad',open=1,high=1,low=1,close=1)])['status'],'data_error')


if __name__=='__main__':unittest.main()
