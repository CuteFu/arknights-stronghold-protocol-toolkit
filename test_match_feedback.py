"""Regression checks for measured combat, decision inputs and scoped controls."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from battle import Battle
from combat_analysis import wave_report
import dashboard
from defense import contact_windows, growth_plan
from experience import strategy_evidence
from planning import compare_economy
from recognition import is_w_label
from round_ledger import RoundLedger
from simulation import SPEED
from test_autonomy import state


class MatchFeedback(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name)/'round-ledger.jsonl'
        self.ledger = RoundLedger(self.path, [1])

    def test_partial_visibility_and_health(self):
        ledger = self.ledger
        ledger.record('rest',round=1,health=25)
        for bars in (['A','B'],['A','B'],[],['B'],['B'],['B']):
            ledger.record('battle_sample',round=1,health=25,bars=dict.fromkeys(bars,100),units={'A':'拜松'})
        self.assertFalse(wave_report(ledger,1)['end_from_next_rest'])
        ledger.record('rest',round=2,health=22)
        result = wave_report(ledger,1)
        self.assertEqual(result['health_loss'],3)
        self.assertEqual([p['tile'] for p in result['possible_losses']],['A'])
        self.assertEqual(result['bars_seen'],{'A':2,'B':5})

    def test_motion_excludes_disconnected_segments(self):
        segment = [dict(row=.5,col=x) for x in (0,2)]
        paths = contact_windows(dict(routes=[dict(boss=True,segments=[segment,segment])]),{'A':{(1,0)}},.5)
        self.assertEqual(paths[0]['travel_seconds'],8)
        self.assertEqual(paths[0]['by_tile']['A']['contact_seconds'],4)
        self.assertEqual(paths[0]['by_tile']['A']['first_seconds'],2)

    def test_full_leader_board_keeps_additional_targets(self):
        game = Battle.__new__(Battle)
        game.ledger, game.simulation, game.catalog, game.reviewed_board = self.ledger, SPEED, {}, None
        boss = 'enemy_9033_acdeer'
        self.ledger.record('boss_context',round=1,boss={'id':boss})
        board = dict(placements=[dict(tile='H5',unit='荒芜拉普兰德',facing='east'),
                                 dict(tile='G1',unit='拜松',facing='east')],tracked_reserves={'深靛':1})
        view = state(round=9,remaining=0,map_id='desert-01',board=board,deployment_tiles={'B1':'high','H5':'high'})
        coverage = game.preflight(view)['coverage']
        self.assertEqual(coverage['deploy_options'],{})
        self.assertEqual({a['tile'] for a in coverage['after_retreat']['additional_attackers']},{'B1'})
        plan = growth_plan(board['placements'],[],board['tracked_reserves'],{},boss,coverage,number=9)
        comparison = plan['projections'][0]['additional_or_replace'][0]
        self.assertGreater(comparison['keep_attackers_dps'],comparison['replace_dps']['H5'])
        board['tracked_reserves']['深靛'] = 10
        self.assertIsNone(game.preflight(view)['coverage']['after_retreat'])

    def test_budget_and_unknown_prices(self):
        options = [dict(op='hold'),dict(op='refresh'),dict(op='sell_upgrade',unit='拜松'),dict(op='buy',slot=1)]
        view = state(free_refresh=True,upgrade_cost=6,board=dict(placements=[],tracked_reserves={'拜松':1}))
        rows = compare_economy(view,dict(name='利滚利'),options=options)['scenarios']
        self.assertEqual(rows[0]['next_budgets'],[15,26])
        self.assertEqual(rows[1]['net_cost'],0)
        self.assertEqual(rows[2]['balance'],0)
        self.assertEqual(rows[3]['balance'],3)
        view['shop'][0]['cost']=None
        self.assertEqual(compare_economy(view,options=options)['scenarios'][-1]['status'],'unavailable_or_unknown')
        self.assertEqual(compare_economy(state(round=9))['scenarios'][0]['next_budgets'],[])

    def test_paired_read_survives_later_layer_change(self):
        ledger=self.ledger
        ledger.record('layer_read',round=3,layers={'炎':1})
        values=dict(round=3,op='buy',unit='拜松',request_id='a',slot=2)
        ledger.record('action',**values,verified=True,prediction={'base':{'炎':2}})
        ledger.record('effect_layers',**values,delta={'炎':2})
        ledger.record('layer_read',round=3,layers={'炎':7})
        self.assertEqual(ledger.layer_audit(3)[0]['observed'],{'炎':2})
        for label in ('W','w.1','W 1','W. 1'):
            self.assertTrue(is_w_label(label))
        self.assertFalse(is_w_label('W12'))

    def test_exploration_history_is_frozen(self):
        for i in range(6):
            self.ledger.run=str(i)
            self.ledger.record('decision_snapshot',strategy='众志合一',model='one')
            self.ledger.record('settlement',outcome='completed' if i==1 else 'interrupted')
            self.ledger.record('reflection',model='one',eligible=i!=0)
        result=strategy_evidence(self.path,'3',SPEED.id,'one')
        self.assertEqual(result['众志合一']['samples'],2)
        self.assertTrue(result['众志合一']['mixed'])
        self.assertFalse(strategy_evidence(self.path,'3',SPEED.id,'two'))

    def test_controls_scoped_to_one_launch(self):
        path=self.path.with_name('deepseek-1234567890.jsonl')
        launch='a'*32
        path.write_text(json.dumps(dict(event='settings',control_id=launch))+'\n','utf8')
        with patch.object(dashboard,'LOCAL',path.parent), patch.object(dashboard,'live',return_value=True):
            with self.assertRaises(ValueError):
                dashboard.state(path,command='stop',launch='b'*32)
            for command in ['pause','resume','stop']:
                self.assertEqual(dashboard.state(path,command=command,launch=launch)['requested'],command)
            with self.assertRaises(ValueError):
                dashboard.state(path,command='resume',launch=launch)
