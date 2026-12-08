"""Offline checks for decisions, input guards and match summaries."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock

from acceptance import distribution
from battle import Action
from deepseek_test import Match, intent_key, review_input
from defense import Placement, estimate_coverage
from deployment import CATALOG
from effects import activation, income_confirmed, plan_effect
from experience import similar
from planning import equipment, item_info, opportunities, sync_slots, transformation_options
from round_ledger import RoundLedger
from strategy import catalog


class DecisionTests(unittest.TestCase):
    def setUp(self):
        self.match = Match.__new__(Match)
        self.match.bench = {4: '空弦'}
        self.match.seen_slots = {4: '空弦'}
        self.match.failed_drags = {(4, 'H5')}
        self.match.failed_sales = set()
        self.match.unconfirmed_offers = set()
        self.match.profiles = {'空弦': {}}
        self.match.record = Mock()
        self.view = dict(round=7, funds=8, remaining=0, upgrade_cost=9, shop_level=5, refresh_cost=1,
                         available_actions=['sell', 'swap', 'buy', 'ready', 'upgrade', 'refresh'],
                         shop=[dict(name='空弦', cost=4, slot=i) for i in (1, 2)],
                         board={'placements': [dict(tile='H5', unit='卡涅利安', facing='east')],
                                'tracked_reserves': {'空弦': 1}})

    def test_failed_preview_has_no_suffix_side_effects(self):
        action = dict(op='swap', expected_unit='空弦', tile='H5', expected_displaced_unit='卡涅利安')
        for i in range(15):
            self.assertEqual(self.match.to_actions(self.view, {'actions': [action, {'op': 'ready'}]}), [])
            self.assertEqual(intent_key(action), intent_key(dict(action, request_id=i)))
        context = dict(self.view, plan=None, seconds_left=30, alerts=[], previous_plan_feedback={},
                       excluded_actions=[intent_key(action)], placement_options={}, bench=self.match.bench,
                       economy=self.match.economy(self.view))
        self.match.decide = Mock(return_value={'index': 0})
        response = self.match.correct(context, {intent_key(action)}, [action, {'op': 'ready'}])
        self.assertEqual(response['actions'], [{'op': 'refresh', 'max_cost': 1}])
        self.match.decide.assert_called_once()
        self.match.failed_drags.clear()
        self.assertEqual(self.match.to_actions(self.view, {'actions': [action]})[0].bench_slot, 4)

    def test_sell_prefix_and_free_choice(self):
        out = {'actions': [dict(op='sell', expected_unit='空弦'), dict(op='upgrade', max_cost=9)]}
        actions = self.match.to_actions(self.view, out)
        self.assertEqual([(a.op, a.bench_slot) for a in actions], [('sell', 4)])
        self.view.update(free_recruit=True)
        out['actions'][0] = dict(op='buy', expected_unit='空弦', slot=1, max_cost=0)
        self.assertEqual(len(self.match.to_actions(self.view, out)), 1)

    def test_economy_scenarios(self):
        for funds in range(10):
            for copies in range(3):
                self.view.update(funds=funds)
                self.view['board']['tracked_reserves']['空弦'] = copies
                result = opportunities(self.view)
                self.assertEqual(result['upgrade_shortfall'], 9-funds)
                self.assertEqual(bool(result['triple_options']), copies > 0)
                if copies:
                    triple = result['triple_options'][0]
                    self.assertEqual(triple['price'], (3-copies)*4)
                    self.assertEqual(triple['affordable'], triple['price'] <= funds)
                    self.assertEqual(result['sale_options'][0]['breaks_pair'], copies == 2)
        self.view.update(shop_level=6, free_recruit=True)
        result = opportunities(self.view)
        self.assertIsNone(result['upgrade_shortfall'])
        self.assertIsNone(result['refresh_balance'])

    def test_carry_requires_interest_strategy_and_another_round(self):
        interest = {'name': '利滚利'}
        self.assertTrue(opportunities(self.view)['expires_on_ready'])
        self.assertFalse(opportunities(self.view, interest)['expires_on_ready'])
        self.view['round'] = 9
        self.assertTrue(opportunities(self.view, interest)['expires_on_ready'])

    def test_full_board_refresh_review_is_optional(self):
        self.view.update(round=9, shop_level=6)
        for funds in range(3, 9):
            self.view['funds'] = funds
            self.view['economy'] = opportunities(self.view)
            review = review_input(self.view, {}, 35)
            self.assertEqual('compare' in review, funds >= 4)
            self.assertNotIn('compare', review_input(self.view, {}, 12))
        self.view['free_recruit'] = True
        self.assertIsNone(opportunities(self.view)['refresh_option'])

    def test_reobserve_after_shop_change(self):
        for op in ('upgrade', 'refresh'):
            proposal = [dict(op=op, max_cost=1), dict(op='buy', expected_unit='空弦', slot=2, max_cost=4)]
            actions = self.match.to_actions(self.view, {'actions': proposal})
            self.assertEqual([a.op for a in actions], [op])
            self.assertEqual(self.match.plan_feedback['reason'], 'reobserve_after_shop_change')

    def test_duplicate_slots_and_missing_names(self):
        entries = [dict(slot=1, unit='空弦'), dict(slot=2, unit='空弦'), dict(slot=3, unit=None)]
        self.assertEqual(sync_slots(entries, {'空弦': 1}), {})
        self.assertEqual(len(sync_slots(entries, {'空弦': 2})), 2)

    def test_equipment_and_strategy_catalogs(self):
        self.assertEqual(len(equipment()), 70)
        self.assertTrue(all(x['effect'] and x['source'] for x in equipment().values()))
        self.assertEqual(item_info('转职球'), item_info('异变同构体'))
        self.assertEqual(item_info('转职球', '炎国短刀')['pairs']['炎国短刀']['bond'], '炎')
        self.assertEqual(item_info('天马之枪')['recipe']['product'], '天马之耀')
        items = [{'name': name} for name in ('变形同构体', '炎国短刀')]
        self.assertFalse(transformation_options(self.view['board'], items, ['炎'])[0]['could_activate'])
        self.assertEqual(sum(activation(c) is not None for c in catalog()), 14)
        for card in catalog():
            if not card['manual_activation']:
                self.assertIsNone(activation(card))

    def test_item_income_and_pending_debit(self):
        before = dict(funds=1, item_slots=[1])
        for name, upper in [('盟约之币', 2), ('驮兽储蓄罐', 12)]:
            for delta in (1, upper):
                self.assertTrue(income_confirmed(name, before, dict(funds=1+delta, item_slots=[])))
            self.assertFalse(income_confirmed(name, before, dict(funds=upper+2, item_slots=[])))
            self.assertFalse(income_confirmed(name, before, dict(funds=2, item_slots=[1])))
        with tempfile.TemporaryDirectory() as d:
            ledger = RoundLedger(Path(d)/'events.jsonl', [5, 8])
            ledger.record('rest', round=6, funds=1)
            ledger.record('action', round=6, op='use_item', unit='夏栎', verified=True, effect='盟约之币',
                          funds_before=1, funds_after=3, coins_spent=None, placement=None)
            ledger.record('action', round=6, op='refresh', unit=None, verified=False, request_id='pending',
                          funds_before=3, funds_after=2, coins_spent=1, placement=None)
            ledger.record('preflight', round=6, report={'funds': 2})
            row = ledger.summary()['rounds'][0]
            self.assertEqual((row['effect_income'], row['confirmed_spend'], row['unattributed_delta']), (2, 0, 0))
            self.assertEqual(row['pending_balance_changes'][0]['request_id'], 'pending')

    def test_block_alias_and_repeated_document(self):
        fake = Mock(strategy=None)
        fake.ledger.events = []
        for item, reason in [('转职球', 'item_and_slot_required'), ('人事部文档', 'deployment_limit_already_nine')]:
            with self.assertRaisesRegex(ValueError, reason):
                plan_effect(fake, Action(op='use_item', effect=item, item_slot=1), dict(self.view, remaining=8), None)
        fake.input_session.request.assert_not_called()

    def test_move_to_boss_without_free_deployment(self):
        board = [Placement(unit='灰喉', tile='H1', facing='west')]
        result = estimate_coverage(CATALOG, 'desert-01', 9, 'enemy_9035_acspider', board, [])
        self.assertTrue(any(m['destination'] in ('B1', 'B2') for m in result['boss_moves']))

    def test_duplicate_deployed_merge_needs_observed_survivor(self):
        with tempfile.TemporaryDirectory() as d:
            ledger = RoundLedger(Path(d)/'events.jsonl', [5, 8])
            for tile in ('H3', 'H4'):
                ledger.record('action', op='buy', verified=True, product_kind='unit', unit='灰喉')
                ledger.record('action', op='deploy', verified=True,
                              placement=dict(unit='灰喉', tile=tile, facing='east'))
            ledger.record('action', op='buy', verified=True, product_kind='unit', unit='灰喉', promoted=True)
            self.assertEqual(ledger.board()['pending_merges']['灰喉'], ['H3', 'H4'])
            ledger.record('merge_resolved', round=2, unit='灰喉', tile='H4', cleared=['H3'])
            board = ledger.board()
            self.assertEqual(board['tracked_reserves'], {})
            self.assertEqual(board['elite_reserves'], {})
            self.assertEqual([(p['tile'], p['elite']) for p in board['placements']], [('H4', True)])

    def test_late_free_recruit_reconciles_once_after_restart(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d)/'events.jsonl'
            ledger = RoundLedger(path, [5, 8])
            for tile in ('G2', 'G5', None):
                ledger.record('action', round=8, op='buy', verified=True, product_kind='unit',
                              unit='烈夏', funds_after=9, coins_spent=2, promoted=False)
                if tile:
                    ledger.record('action', round=8, op='deploy', verified=True,
                                  placement=dict(unit='烈夏', tile=tile, facing='east'))
            view = dict(round=8, funds=9, free_recruit=True)
            ledger.check_delayed_merge(dict(view, funds=8))
            self.assertFalse(ledger.board()['pending_merges'])
            ledger.check_delayed_merge(view)
            ledger = RoundLedger(path, [5, 8])
            ledger.check_delayed_merge(view)
            self.assertEqual(ledger.board()['pending_merges'], {'烈夏': ['G2', 'G5']})
            self.assertEqual(len([e for e in ledger.events if e['event'] == 'delayed_merge']), 1)
            ledger.record('merge_resolved', round=8, unit='烈夏', tile='G2')
            self.assertEqual(ledger.board()['tracked_reserves'], {})

    def test_retrieval_only_finished_current_version(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d)/'events.jsonl'
            ledger = RoundLedger(path, [1, 2])
            for i in range(20):
                ledger.run = str(i)
                ledger.record('decision_snapshot', round=3, units=[], strategy='夕', boss='A', funds=i, level=3)
                ledger.record('settlement', outcome='interrupted', rounds_cleared=8)
            ledger.run = '19'
            with path.open('a', encoding='utf-8') as stream:
                for e in ledger.events[-2:]:
                    print(json.dumps(dict(e, run='old', revision='old')), file=stream)
            for i in range(20):
                matches = similar(ledger, 3, 'A' if i % 2 else 'B')
                self.assertEqual(len(matches), 3 if i % 2 else 0)
                self.assertFalse(any(e['run'] in ('old', '19') for e in matches))
            ledger.run = '2'
            matches = similar(ledger, 3, 'A')
            self.assertEqual({m['run'] for m in matches}, {'0', '1'})
            self.assertTrue(all(m['matching_runs'] == 2 for m in matches))
            self.assertEqual(distribution(range(1, 101))['p95'], 95)


if __name__ == '__main__':
    unittest.main()
