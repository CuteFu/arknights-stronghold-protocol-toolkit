"""Append observations and verified actions, grouped by game window and match."""
import json
from collections import Counter
from datetime import datetime
from uuid import uuid4

from experience import REVISION
from simulation import SPEED


def ordinary_copies(board, name):
    reserves = board['tracked_reserves'].get(name, 0) - board.get('elite_reserves', {}).get(name, 0)
    return reserves + sum(p['unit'] == name and not p.get('elite') for p in board['placements'])


class RoundLedger:
    def __init__(self, path, window_identity, simulation=SPEED):
        self.simulation = simulation
        self.path = path
        self.window_identity = list(window_identity)
        self.run = uuid4().hex
        self.events = []
        if path.exists():
            with path.open(encoding='utf-8') as stream:
                for line in stream:
                    try:
                        event = json.loads(line)
                        if event.get('window') != self.window_identity:
                            continue
                        if event['run'] != self.run:
                            self.run = event['run']
                            self.events.clear()
                        self.events.append(event)
                    except (ValueError, KeyError, AttributeError):
                        continue
        if self.events and self.events[-1].get('mode_id', SPEED.id) != simulation.id:
            self.events.clear()
            self.run = uuid4().hex
        self.current_round = next((event['round'] for event in reversed(self.events)
                                   if event.get('round') is not None), None)
        self.finished = any(event['event'] == 'settlement' for event in self.events)

    def record(self, event, **fields):
        row = {'at': datetime.now().astimezone().isoformat(), 'run': self.run, 'revision': REVISION,
               'window': self.window_identity, 'event': event, **fields, 'mode_id': self.simulation.id}
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open('a', encoding='utf-8') as stream:
            print(json.dumps(row, ensure_ascii=False), file=stream)
        self.events.append(row)

    def observe(self, state):
        if state['phase'] == 'settlement' and not self.finished:
            self.record('settlement', outcome=state.get('outcome'), rounds_cleared=state.get('rounds_cleared'))
            self.finished = True
        number = state['round']
        if state['phase'] != 'rest' or number is None:
            return
        if number == 1 and (self.finished or (self.current_round or 0) > 1):
            self.run = uuid4().hex
            self.events.clear()
            self.current_round = None
            self.finished = False
        if state['remaining'] is None:
            return
        if self.current_round is None or number > self.current_round:
            self.current_round = number
            self.record('rest', round=number, funds=state['funds'], remaining=state['remaining'],
                        health=state['health'], map_id=state['map_id'])

    def latest(self, kind, number=None):
        return next((event for event in reversed(self.events) if event['event'] == kind
                     and (number is None or event.get('round') == number)), None)

    def check_delayed_merge(self, state):
        if not state.get('free_recruit') or state.get('funds') is None:
            return
        last = self.latest('action', state['round'])
        if (not last or not last.get('verified') or last.get('promoted') or not last.get('coins_spent')
                or last.get('product_kind') != 'unit' or last.get('op') not in ('buy', 'confirm_purchase')
                or last.get('funds_after') != state['funds']):
            return
        board = self.board()
        name = last['unit']
        if ordinary_copies(board, name) == 3 and name not in board['pending_merges']:
            self.record('delayed_merge', round=state['round'], unit=name, purchase_at=last['at'],
                        request_id=last.get('request_id'))

    def reconciled_events(self):
        merged = {e['purchase_at'] for e in self.events if e['event'] == 'delayed_merge'}
        for event in self.events:
            if event['event'] == 'action' and event.get('at') in merged:
                yield dict(event, promoted=True)
            else:
                yield event

    def board(self):
        on_board = {}
        purchased = Counter()
        promoted = Counter()
        reviewed_round = None
        pending_merges = {}
        for event in self.reconciled_events():
            if event['event'] == 'verified_copy':
                purchased[event['unit']] += 1
            if event['event'] == 'merge_resolved':
                survived = event['tile']
                for tile in pending_merges.pop(event['unit'], []):
                    if tile != survived:
                        on_board.pop(tile, None)
                if survived in on_board:
                    on_board[survived]['elite'] = True
            if event['event'] == 'board_review':
                pending_merges.clear()
                on_board = {placement['tile']: dict(placement) for placement in event['placements']}
                reviewed_round = event['round']
            if event['event'] != 'action' or not event['verified']:
                continue
            if event['op'] == 'use_item' and event.get('tile') in on_board:
                from planning import item_info
                item = item_info(event.get('effect'))
                if item and not item['consumed']:
                    slot = on_board[event['tile']].setdefault('equipment', [])
                    recipe = item.get('recipe', {})
                    other = next((x for x in slot if x in recipe.get('components', []) and x != item['name']), None)
                    if other:
                        slot.remove(other)
                        slot.append(recipe['product'])
                    else:
                        slot.append(item['name'])
            if event['op'] == 'retreat':
                on_board.pop(event['tile'], None)
            if event.get('placement'):
                placement = dict(event['placement'])
                name = placement['unit']
                if promoted[name] and promoted[name] == purchased[name]:
                    placement['elite'] = True
                on_board[placement['tile']] = placement
            if event['op'] in ('buy', 'confirm_purchase') and event.get('product_kind') == 'unit':
                purchased[event['unit']] += 1
            if event['op'] == 'use_strategy' and event.get('effect') == '幻画为真':
                purchased[event['unit']] += 1
            if event['op'] == 'sell':
                purchased[event['unit']] -= 1
                promoted[event['unit']] = min(promoted[event['unit']], max(0, purchased[event['unit']]))
            if event.get('promoted'):
                purchased[event['unit']] -= 2
                promoted[event['unit']] += 1
                copies = [p for p in on_board.values() if p['unit'] == event['unit'] and not p.get('elite')]
                if len(copies) == 1:
                    copies[0]['elite'] = True
                elif len(copies) > 1:
                    pending_merges[event['unit']] = [p['tile'] for p in copies]
        purchased.subtract(p['unit'] for p in on_board.values())
        promoted.subtract(p['unit'] for p in on_board.values() if p.get('elite'))
        return {'placements': list(on_board.values()), 'pending_merges': pending_merges, 'verified': False, 'source': 'verified_actions',
                'last_reviewed_round': reviewed_round, 'elite_reserves': dict(+promoted), 'tracked_reserves': dict(+purchased)}

    def pending_layers(self, number):
        for e in reversed(self.events):
            if e.get('round') != number:
                continue
            if e['event'] == 'layer_read':
                return False
            if e['event'] == 'action' and e.get('verified') and (e.get('prediction') or {}).get('base'):
                return True
        return False

    def layer_audit(self, number=None):
        rows, pending, prior, other = [], [], None, False
        for event in self.reconciled_events():
            wave = event.get('round')
            if number is not None and wave != number:
                continue
            if event['event'] == 'rest':
                pending, prior, other = [], None, False
            if event['event'] == 'action':
                if event.get('verified') and event.get('prediction'):
                    row = dict(round=wave, unit=event.get('unit'), request_id=event.get('request_id'),
                               slot=event.get('slot'), promoted=event.get('promoted'), predicted=event['prediction'], observed=None, status='pending')
                    rows.append(row)
                    pending.append(row)
                    other |= bool(event.get('promoted') or event['prediction'].get('free'))
                elif event.get('op') not in ('open_shop', 'close_shop'):
                    other = True
            if event['event'] == 'effect_layers' and pending and event.get('op') == 'buy':
                row = pending[-1]
                keys = row['predicted'].get('base') or {}
                if (event['request_id'] == row['request_id'] and event.get('slot') == row['slot']
                        and event.get('unit') == row['unit'] and keys and event.get('delta') and not row['predicted'].get('free')):
                    row['direct_delta'] = event['delta']
                    if event['delta'] == keys and not row.get('promoted'):
                        row.update(status='consistent', observed=event['delta'], source='action_pair')
            if event['event'] == 'layer_read':
                now = event['layers']
                if prior and len(pending) == 1 and not other:
                    row = pending[0]
                    keys = row['predicted'].get('base') or {}
                    actual = {k: now[k]-prior[k] for k in keys if None not in (now.get(k), prior.get(k))}
                    if actual and row.get('source') != 'action_pair' and not row['predicted'].get('free') and not row.get('promoted'):
                        row.update(observed=actual, status='consistent' if actual == keys else
                                   'partial' if len(actual)<len(keys) else 'conflict')
                prior, pending, other = now, [], False
        return rows

    def summary(self, number=None):
        rounds = {}
        for event in self.reconciled_events():
            wave = event.get('round')
            if wave is None or (number is not None and wave != number):
                continue
            if event['event'] not in ('rest', 'action', 'preflight', 'wave_scout'):
                continue
            row = rounds.setdefault(wave, {'round': wave, 'funds_on_entry': None,
                                           'confirmed_spend': 0, 'sale_income': 0, 'purchases': [], 'actions': [],
                                           'effect_income': 0, 'unreconciled_debits': [], 'pending_balance_changes': []})
            if event['event'] == 'rest':
                row['funds_on_entry'] = event['funds']
            elif event['event'] in ('preflight', 'wave_scout'):
                row[event['event']] = event['report']
                if event['event'] == 'preflight':
                    row['funds_before_ready'] = event['report'].get('funds')
                    row['remaining_before_ready'] = event['report'].get('remaining')
                    row['ready_override_reason'] = event.get('override_reason')
            elif event['event'] == 'action':
                row['actions'].append({k: event[k] for k in ('op', 'unit', 'verified', 'funds_before',
                                                            'funds_after', 'coins_spent', 'placement')})
                if event['verified'] and event['op'] == 'sell':
                    row['sale_income'] += event['funds_after'] - event['funds_before']
                before, after = event['funds_before'], event['funds_after']
                if None not in (before, after) and before != after:
                    if not event['verified']:
                        row['pending_balance_changes'].append({
                            'op': event['op'], 'effect': event.get('effect'), 'delta': after - before,
                            'request_id': event.get('request_id')})
                    elif event['op'] in ('use_strategy', 'use_item') and after > before:
                        row['effect_income'] += after - before
                if event['verified'] and event['coins_spent'] is not None:
                    row['confirmed_spend'] += event['coins_spent']
                elif not event['verified'] and event['coins_spent']:
                    row['unreconciled_debits'].append(event['coins_spent'])
                if event['verified'] and event['op'] in ('buy', 'confirm_purchase'):
                    row['purchases'].append({'name': event['unit'], 'kind': event.get('product_kind'),
                                             'coins': event['coins_spent'], 'promoted': event.get('promoted', False)})
        strategy = (self.latest('opening_intel') or {}).get('strategy') or {}
        from combat_analysis import wave_report
        for row in rounds.values():
            row['combat'] = wave_report(self, row['round'])
            previous = rounds.get(row['round']-1, {}).get('funds_before_ready')
            if previous is not None and row['funds_on_entry'] is not None:
                row['carried'] = previous if strategy.get('name') == '利滚利' else 0
                row['round_income'] = row['funds_on_entry']-row['carried']
                row['expired'] = previous-row['carried']
            if row['funds_on_entry'] is not None and row.get('funds_before_ready') is not None:
                row['unexplained_delta'] = (row['funds_before_ready'] - row['funds_on_entry']
                                            + row['confirmed_spend'] - row['sale_income'] - row['effect_income'])
                row['unattributed_delta'] = row['unexplained_delta'] - sum(
                    change['delta'] for change in row['pending_balance_changes'])
        settlement = self.latest('settlement')
        return {**self.simulation.info(), 'run': self.run, 'opening_intel': self.latest('opening_intel'),
                'rounds': list(rounds.values()), 'board': self.board(),
                'battle_samples': [e for e in self.events if e['event'] == 'battle_sample'
                                   and (number is None or e['round'] == number)],
                'layer_events': [e for e in self.events if e['event']=='effect_layers' and (number is None or e['round']==number)],
                'layer_audit': self.layer_audit(number), 'settlement': settlement}
