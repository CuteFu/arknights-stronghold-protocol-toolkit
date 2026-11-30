"""Append observations and verified actions, grouped by game window and match."""
import json
from collections import Counter
from datetime import datetime
from uuid import uuid4


class RoundLedger:
    def __init__(self, path, window_identity):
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
        self.current_round = next((event['round'] for event in reversed(self.events)
                                   if event.get('round') is not None), None)
        self.finished = any(event['event'] == 'settlement' for event in self.events)

    def record(self, event, **fields):
        row = {'at': datetime.now().astimezone().isoformat(), 'run': self.run,
               'window': self.window_identity, 'event': event, **fields}
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open('a', encoding='utf-8') as stream:
            print(json.dumps(row, ensure_ascii=False), file=stream)
        self.events.append(row)

    def observe(self, state):
        if state['phase'] == 'settlement' and not self.finished:
            self.record('settlement', outcome=state.get('outcome'), rounds_cleared=state.get('rounds_cleared'))
            self.finished = True
        number = state['round']
        if state['phase'] != 'rest' or state['remaining'] is None or number is None:
            return
        if number == 1 and (self.finished or (self.current_round or 0) > 1):
            self.run = uuid4().hex
            self.events.clear()
            self.current_round = None
            self.finished = False
        if self.current_round is None or number > self.current_round:
            self.current_round = number
            self.record('rest', round=number, funds=state['funds'], remaining=state['remaining'],
                        health=state['health'], map_id=state['map_id'])

    def latest(self, kind, number=None):
        return next((event for event in reversed(self.events) if event['event'] == kind
                     and (number is None or event.get('round') == number)), None)

    def board(self):
        on_board = {}
        purchased = Counter()
        reviewed_round = None
        for event in self.events:
            if event['event'] == 'board_review':
                on_board = {placement['tile']: dict(placement) for placement in event['placements']}
                reviewed_round = event['round']
            if event['event'] != 'action' or not event['verified']:
                continue
            if event.get('placement'):
                placement = dict(event['placement'])
                on_board[placement['tile']] = placement
            if event['op'] in ('buy', 'confirm_purchase') and event.get('product_kind') == 'unit':
                purchased[event['unit']] += 1
            if event.get('promoted'):
                purchased[event['unit']] -= 2
                for placement in on_board.values():
                    if placement['unit'] == event['unit']:
                        placement.update(elite=True)
                        break
        purchased.subtract(p['unit'] for p in on_board.values())
        return {'placements': list(on_board.values()), 'verified': False, 'source': 'verified_actions',
                'last_reviewed_round': reviewed_round, 'tracked_reserves': dict(+purchased)}

    def summary(self, number=None):
        rounds = {}
        for event in self.events:
            wave = event.get('round')
            if wave is None or (number is not None and wave != number):
                continue
            if event['event'] not in ('rest', 'action', 'preflight', 'wave_scout'):
                continue
            row = rounds.setdefault(wave, {'round': wave, 'funds_on_entry': None,
                                           'confirmed_spend': 0, 'purchases': [], 'actions': [],
                                           'unreconciled_debits': []})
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
                if event['verified'] and event['coins_spent'] is not None:
                    row['confirmed_spend'] += event['coins_spent']
                elif not event['verified'] and event['coins_spent']:
                    row['unreconciled_debits'].append(event['coins_spent'])
                if event['verified'] and event['op'] in ('buy', 'confirm_purchase'):
                    row['purchases'].append({'name': event['unit'], 'kind': event.get('product_kind'),
                                             'coins': event['coins_spent'], 'promoted': event.get('promoted', False)})
        settlement = self.latest('settlement')
        return {'run': self.run, 'opening_intel': self.latest('opening_intel'),
                'rounds': list(rounds.values()), 'board': self.board(),
                'battle_samples': [e for e in self.events if e['event'] == 'battle_sample'
                                   and (number is None or e['round'] == number)],
                'settlement': settlement}
