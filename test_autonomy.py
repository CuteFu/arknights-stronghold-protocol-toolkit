"""Boundary cases for the single-model decision and evidence contracts."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch
from battle import Battle, Action
from input_session import run_input
import numpy as np

from acceptance import campaign
from deepseek_test import Match, ablate, purchase_intent
from opening import roster_options, roster_verified
from defense import FACINGS, Placement, attack_cells, estimate_coverage
from experience import similar, save_review
from mechanics import acquisition, compare_lineup, layer_trades, mechanism_index, shop_slots
from planning import opportunities
from round_ledger import RoundLedger
from routes import MAPS, round_routes
from simulation import SPEED, Simulation


def state(**more):
    view = dict(round=3, funds=5, remaining=1, state_rev=1, shop_level=4, upgrade_cost=5, refresh_cost=1,
                shop=[dict(slot=1, name='拜松', cost=2)],
                board=dict(placements=[], tracked_reserves={}),
                available_actions=['buy','upgrade','refresh','ready','deploy','sell'])
    return dict(view, **more)


class Autonomy(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name)/'events.jsonl'

    def test_decision_prefix_and_rejection(self):
        m = Match.__new__(Match)
        m.record = Mock()
        m.seen_slots = m.bench = {}
        m.failed_sales = m.failed_drags = m.unconfirmed_offers = set()
        m.profiles = {'拜松':{}}
        buy = dict(op='buy', slot=1, expected_unit='拜松',max_cost=2)
        for n in range(1,7):
            for barrier in ('refresh','upgrade','ready','unknown','sell'):
                actions = [buy]*n+[dict(op=barrier,max_cost=4)]
                accepted = m.to_actions(state(),dict(actions=actions))
                self.assertLessEqual(len(accepted),4)
                self.assertEqual(m.record.call_args.kwargs['unsubmitted'],actions[len(accepted):])
        v = state(board=dict(placements=[],tracked_reserves={'拜松':2}))
        m.bench={1:'拜松',2:'拜松'}
        sale = dict(op='sell',expected_unit='拜松')
        self.assertFalse(m.to_actions(v,dict(actions=[sale])))
        self.assertEqual(m.to_actions(v,dict(actions=[dict(sale,bench_slot=2)]))[0].bench_slot,2)
        for op in ['ready','upgrade','refresh']:
            self.assertEqual(m.to_actions(v,dict(actions=[dict(op=op,max_cost=5)]))[0].op,op)

    def test_acquisition_evidence(self):
        self.assertGreaterEqual(len(mechanism_index()['rows']),200)
        self.assertEqual(acquisition('灵知',5)[0],{})
        self.assertEqual(acquisition('折光',5)[0],{})
        self.assertEqual(acquisition('截云',5)[0],{'炎':5})
        self.assertEqual(acquisition('截云',None)[0],{})
        self.assertEqual(acquisition('角峰',3)[0],{})
        for price in [None,0,1,2,4]:
            for disabled in [[],['炎']]:
                for copies in range(4):
                    view = state(shop=[dict(name='拜松', cost=price, slot=1)],
                                 board=dict(placements=[],tracked_reserves={'拜松':copies}))
                    option = layer_trades(view,disabled)['layer_trades'][0]
                    self.assertEqual(option['base_layers'],{'坚守':2} if disabled else {'炎':2,'坚守':2})
                    net = price-1 if price is not None and copies<2 else None
                    self.assertEqual(option['net_cost_estimate'],net)
                    self.assertEqual(bool(option['layers_per_gold']),net is not None and net>0)
                    self.assertEqual(option['merge_risk'],copies>=2)
        ledger=RoundLedger(self.path,[1])
        for i in range(4):
            ledger.record('rest', round=i)
            ledger.record('layer_read', round=i, layers={'炎':4})
            ledger.record('action', round=i, verified=True, prediction=dict(base={'炎':2}), unit='拜松')
            self.assertTrue(ledger.pending_layers(i))
            if i==2:
                ledger.record('action', round=i,verified=True)
            ledger.record('layer_read', round=i, layers={'炎':6+i} if i<3 else {})
            self.assertFalse(ledger.pending_layers(i))
        self.assertEqual([r['status'] for r in ledger.layer_audit()],['consistent','conflict','pending','pending'])

    def test_economy_and_roster(self):
        self.assertEqual(shop_slots(SPEED,4),5)
        self.assertEqual(shop_slots(Simulation('standard',1),4),6)
        for i in range(30):
            view = state(round=9,funds=i%10,refresh_cost=i%3,upgrade_cost=i%6,
                         shop=[dict(name='拜松',slot=s+1,cost=i%4) for s in range(4+i%3)])
            result=opportunities(view)
            gold=i%10-i%6
            self.assertEqual(result['upgrade']['balance_after'],gold if gold>=0 else None)
            self.assertEqual(result['future_income'],[])
            self.assertIsNone(result['upgrade']['tier_odds'])
            for reserve,count in result['rolls_by_reserved_gold'].items():
                self.assertEqual(count,(i%10-int(reserve))//(i%3))
        for i in range(15):
            count=8+i%2
            v=state(remaining=0,board=dict(placements=[dict(tile=str(k),unit='拜松') for k in range(count)],
                                         tracked_reserves={}))
            self.assertFalse(compare_lineup(v,[],['空弦'])['fits_capacity'])
            result=compare_lineup(v,[str(i%count)],['空弦'])
            self.assertTrue(result['fits_capacity'])
            self.assertNotIn('炎',result['lost'])
            self.assertTrue(compare_lineup(v,['0','1'],['空弦','黍'])['fits_capacity'])
        with self.assertRaises(ValueError):
            compare_lineup(v,['0','0'],[])

    def test_geometry(self):
        self.assertEqual([next(iter(attack_cells([(1,0)],(0,0),d))) for d in FACINGS],
                         [(1,0),(0,1),(-1,0),(0,-1)])
        for field in sorted(set(MAPS.values())):
            sim=Simulation('standard',10)
            for n in [4,14,15]:
                boss=(round_routes(field,n,None,sim).get('candidates') or [{}])[0].get('boss_id')
                result=estimate_coverage({},field,n,boss,[],['空弦'],sim,dict(unit='空弦'))
                self.assertEqual(result['status'],'estimated')
                self.assertEqual(result['returned'], result['candidate_count'])
                self.assertEqual(len({(row['grid'],row['facing']) for row in result['rows']}),result['returned'])
                self.assertTrue(all(r['calibration']!='verified' for r in result['rows']))
        p=Placement(unit='空弦',tile='H1',facing='east')
        data=estimate_coverage({},'m01',4,None,[p],['空弦'],SPEED,dict(unit='空弦',source_tile='H1',tile='H1'))
        self.assertEqual(data['returned'],4)
        self.assertEqual(data['rows'][0]['variants'][0]['lost'],[])

    def test_reflection_isolation(self):
        ledger = RoundLedger(self.path,[1])
        note=dict(evidence_round=3,situation='s',choice='c',observed='o',hypothesis='h',alternative='a',check='t')
        self.assertEqual(save_review(ledger,'one',note)['status'],'not_settled')
        for i in range(21):
            ledger.run=str(i)
            ledger.events.clear()
            model='one' if i%2 else 'two'
            ledger.record('decision_snapshot', round=3, units=[], strategy='夕', boss='A', funds=i, shop_level=3,model=model)
            ledger.record('action',round=3,verified=True,op='ready',unit=None,placement=None,funds_before=i,funds_after=i,coins_spent=0)
            ledger.record('settlement',outcome='completed' if i<4 else 'interrupted',rounds_cleared=8)
            self.assertEqual(save_review(ledger,model,dict(note,evidence_round=2))['status'],'invalid_evidence')
            self.assertEqual(save_review(ledger,model,note)['status'],'recorded')
            self.assertEqual(save_review(ledger,model,note)['status'],'already_recorded')
        for i in range(21):
            ledger.run=str(i)
            matches=similar(ledger,3,'A',model='one')
            self.assertTrue(all(int(e['run'])<i and e['model']=='one' and e['hypothesis'] for e in matches))
            if i>8:
                self.assertEqual(len({e['outcome'] for e in matches}),2)
            self.assertEqual(similar(ledger,3,'A',model='unknown'),[])
        self.assertEqual(ablate(dict(past_matches=matches,plan='current'),'history'),dict(plan='current'))

    def test_pending_purchase_and_short_roster(self):
        buy=dict(op='buy',slot=2,max_cost=3,expected_unit='瑰盐')
        state=dict(phase='purchase_confirmation',purchase=dict(slot=2,cost=3,name='瑰盐人'),round=6)
        reply=dict(state=state,completed=[{}])
        self.assertEqual(purchase_intent([{},buy],reply)['expected_unit'],'瑰盐')
        self.assertIsNone(purchase_intent([buy],reply))
        overlay = dict(status='effect_unconfirmed',state={'phase':'unknown'},completed=[],
                       failure=dict(reason='input_requires_rest_phase'))
        self.assertIsNone(purchase_intent([buy],overlay))
        self.assertEqual(purchase_intent([buy],overlay,request_round=6)['round'],6)
        self.assertIsNone(purchase_intent([dict(buy,op='sell')],overlay,request_round=6))
        self.assertIsNone(purchase_intent([{},buy],dict(reply,status='stale_state')))
        resume = dict(op='confirm_purchase',slot=2,expected_unit='瑰盐',max_cost=3)
        failure = dict(state=state,completed=[],status='purchase_confirmation_mismatch',
                       failure=dict(stage='before_input'))
        prior = purchase_intent([{},buy],reply)
        stale = dict(failure,status='stale_state',failure=None)
        self.assertEqual(purchase_intent([resume],stale,prior),prior)
        self.assertIsNone(purchase_intent([resume],stale))
        self.assertIsNone(purchase_intent([resume],stale,dict(prior,round=5)))
        self.assertIsNotNone(purchase_intent([resume],failure))
        self.assertIsNone(purchase_intent([resume],dict(failure,failure=dict(stage='verifying_effect'))))
        for changes in [dict(max_cost=2),dict(slot=4),dict(op='upgrade')]:
            self.assertIsNone(purchase_intent([{},dict(buy,**changes)],reply))
        options=roster_options([dict(slot=1,tier='V',disabled=False,name_readable=False),
                                dict(slot=3,tier='V',disabled=True,name=['A']),
                                dict(slot=5,tier='V',disabled=False,name=['B'])])
        self.assertEqual(options,{'V':[5],'VI':[]})
        self.assertTrue(roster_verified(dict(selected_v=['1/2'],selected_vi=['0/2']),[5]))
        self.assertFalse(roster_verified(dict(selected_v=['0/2'],selected_vi=['0/2']),[5]))

    def test_ablation_leaves_facts_intact(self):
        context = dict(coverage=dict(variants=[]),economy=dict(layer_trades=[1],shop_level=2),
                       board=[1],alerts=['uncovered_air_route'])
        self.assertNotIn('coverage',ablate(context,'coverage'))
        self.assertIn('coverage',context)
        self.assertEqual(ablate(context,'layers')['economy'],dict(shop_level=2))
        self.assertEqual(ablate(context,'coverage')['alerts'],context['alerts'])
        self.assertIn('layer_trades',context['economy'])

    def test_full_equipment_asks_for_explicit_target(self):
        panel=dict(unit='空弦',incoming='突袭手雷',data={'name':'突袭手雷'},
                   worn=[dict(name=n,data={'name':n}) for n in ('叙拉古正装','源石溶剂')])
        state=dict(phase='equipment_full',round=9,available_actions=['resolve_equipment'],replacement=panel)
        current=Mock()
        current.ledger.latest.return_value=None
        with self.assertRaisesRegex(ValueError,'equipment_target_unverified'):
            Battle.plan(current,Action(op='resolve_equipment',slot=1),state,None)
        window=Mock()
        frame=np.zeros((1080,1920,3),dtype=np.uint8)
        window.capture.return_value=frame
        obs=Mock()
        obs.mode_matches.return_value=True
        obs.replacement.return_value=panel
        msg=dict(op='resolve_equipment',panel=['空弦','突袭手雷','叙拉古正装','源石溶剂'],slot=None)
        with patch('input_session.worker_observer',return_value=obs),patch('input_session.rest_theme',return_value='cyber'):
            self.assertEqual(run_input(msg,lambda:None,window,{})['status'],'ok')
            window.click.assert_called_once_with((1846,284))
            window.click.reset_mock()
            self.assertNotEqual(run_input(dict(msg,slot=2,panel=['wrong']),lambda:None,window,{})['status'],'ok')
            window.click.assert_not_called()
            initial = dict(panel, replacement_buttons=['销毁并替换','销毁并替换'])
            confirm = dict(panel, replacement_buttons=['确认销毁','销毁并替换'])
            with patch('input_session.time.sleep'):
                obs.replacement.side_effect=[initial, dict(confirm,unit='其他干员')]
                self.assertNotEqual(run_input(dict(msg,slot=1),lambda:None,window,{})['status'],'ok')
                window.click.assert_called_once_with((1285,893))
                window.click.reset_mock()
                obs.replacement.side_effect=[initial, confirm]
                self.assertEqual(run_input(dict(msg,slot=1),lambda:None,window,{})['status'],'ok')
                self.assertEqual(window.click.call_count,2)

    def test_leader_alternatives_survive_correction(self):
        from deepseek_test import leader_choices
        move = dict(op='move', expected_unit='深靛', tile='H1', destination='H5', facing='east',
                    after=dict(boss_cells=10), before=dict(boss_cells=0), healed=False)
        ctx = dict(alerts=['no_estimated_boss_coverage'], coverage=dict(boss_moves=[move,move]),
                   round=14, plan=None, funds=0, remaining=0, seconds_left=35, previous_plan_feedback=None,
                   excluded_actions=[], placement_options={}, bench={}, shop=[], upgrade_cost=None,
                   refresh_cost=1, available_actions=['move','ready'])
        self.assertEqual(leader_choices(ctx)['alternatives'],[move])
        agent = Mock(without=None)
        agent.decide.return_value = dict(index=0)
        action = Match.correct(agent, ctx, set(), [dict(op='sell')])['actions'][0]
        self.assertEqual(Action(**action).destination,'H5')
        self.assertEqual(agent.decide.call_args.args[0]['choices'][-1],dict(op='ready'))
        self.assertIsNone(leader_choices(dict(ctx,alerts=[])))

    def test_unexpected_preview_is_camera_specific(self):
        current = Mock(simulation=Simulation('standard',6))
        current.ledger.events = [dict(event='preview_mismatch', camera='normal', map_id='m10',
                                      tile='H2', preview_tile='H3')]
        self.assertEqual(Battle.disputed_tiles(current,dict(round=5,map_id='m10')),{'H2':'H3'})
        for n, name in [(14,'m10'), (5,'m06')]:
            self.assertFalse(Battle.disputed_tiles(current,dict(round=n,map_id=name)))
        with self.assertRaisesRegex(ValueError,'target_disagrees'):
            Battle.plan_deploy(current,Action(op='deploy',tile='H2'),dict(preview_mismatches={'H2':'H3'}),None)

    def test_bounty_amounts_are_observed(self):
        from recognition import Observer
        obs = Observer.__new__(Observer)
        obs.simulation = Simulation('standard',9)
        obs.read = Mock(side_effect=[['悬赏决策'],['弑君者·悬赏'],['添加1个弑君者'],['将其击倒者获得1资金'],
                                     ['源石虫·特训'],['添加1只源石虫，但不获得资金'],
                                     ['悬赏·损伤II'],['添加1只目标，击倒者获得资金']])
        cards = obs.supply(np.zeros((1080,1920,3),dtype=np.uint8))
        self.assertIn('1资金',cards[0]['effect'])
        self.assertIn('不获得资金',cards[1]['effect'])
        self.assertIsNone(cards[2]['effect'])

    def test_batch_diagnostics(self):
        from acceptance import diagnostics
        rows = [dict(event='action_request', request_id='a', actions=[
                    dict(op='buy'), dict(op='upgrade'), dict(op='refresh')]),
                dict(event='action_receipt', request_id='a', completed=[dict(index=0, op='buy')],
                     failure=dict(index=1, stage='before_input')),
                dict(event='local', tool='apply', ms=5000, at='t', result={}),
                dict(event='action_request', request_id='b', actions=[dict(op='sell')])]
        report = diagnostics(rows)
        for op, classification in zip(('buy','upgrade','refresh','sell'),
                                       ('confirmed','blocked','skipped_suffix','unknown')):
            self.assertEqual(report['by_operation'][op], {'submitted':1, classification:1})
        self.assertEqual(report['slow_calls'][0]['ms'],5000)

    def test_incomplete_sample(self):
        self.path.write_text(json.dumps(dict(event='settings',**SPEED.info())),encoding='utf8')
        self.assertEqual(campaign([self.path])['verdict'],'insufficient_or_mixed')
