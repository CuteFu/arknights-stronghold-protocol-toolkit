"""Retrieve completed, same-revision matches from the local round ledger."""
import json
from collections import Counter, defaultdict
from functools import lru_cache
from pathlib import Path

from routes import SEASON
from simulation import SPEED

REVISION = SEASON['assistant_revision']


@lru_cache(maxsize=1)
def read_runs(path, current_run, mode_id):
    """Freeze the append-only history at this match's first event, including during replay."""
    runs = defaultdict(list)
    with Path(path).open(encoding='utf-8') as stream:
        for line in stream:
            try:
                event = json.loads(line)
                if event.get('run') == current_run:
                    break
                if (event.get('mode_id', SPEED.id) == mode_id and event.get('revision') == REVISION and event.get('run')
                        and event.get('event') in ('decision_snapshot', 'settlement', 'reflection')):
                    runs[event['run']].append(event)
            except (ValueError, AttributeError):
                continue
    return runs


def similar(ledger, number, boss=None, strategy=None, pool=(), model=None, map_id=None):
    if not ledger.path.is_file():
        return []
    runs = read_runs(ledger.path, ledger.run, ledger.simulation.id)
    board = {p['unit'] for p in ledger.board()['placements']}
    candidates = []
    for run, rows in runs.items():
        if run == ledger.run:
            continue
        end = next((e for e in reversed(rows) if e['event'] == 'settlement'), None)
        history = [e for e in rows if e.get('round') == number and e['event'] == 'decision_snapshot']
        if not end or not history:
            continue
        sample = history[-1]
        if model and any(e.get('model') != model for e in rows if e['event'] == 'decision_snapshot'):
            continue
        if model and any(e['event']=='reflection' and not e.get('eligible') for e in rows):
            continue
        note = next((e for e in rows if e['event'] == 'reflection' and model and e.get('model') == model
                     and e.get('evidence_round') == number and e.get('eligible')), None)
        shared = board.intersection(sample['units'])
        same_boss = bool(boss and boss == sample.get('boss'))
        same_plan = bool(strategy and strategy == sample.get('strategy'))
        common = set(filter(None, pool or ())).intersection(sample.get('pool') or ())
        if not (same_boss or same_plan or len(shared) >= 2):
            continue
        score = int(bool(map_id and map_id == sample.get('map_id'))) + 5*same_boss + 3*same_plan + len(shared) + len(common)
        candidates.append((score, sample['at'], {
            'run': run, 'model': sample.get('model', 'unknown'), 'map_id': sample.get('map_id'),
            'hypothesis': note['note'] if note else None, 'boss': sample.get('boss'), 'strategy': sample.get('strategy'),
            'shared_units': sorted(shared), 'common_pool': sorted(filter(None, common)),
            'different_units': sorted(set(sample['units']) - board), 'same_boss': same_boss,
            'same_strategy': same_plan, 'round': number,
            'shop_level': sample.get('shop_level', sample.get('level')), 'funds': sample['funds'], 'plan': sample.get('plan'),
            'outcome': end.get('outcome'), 'cleared': end.get('rounds_cleared')}))
    ordered = [dict(entry, matching_runs=len(candidates)) for _, _, entry in
               sorted(candidates, key=lambda c: c[:2], reverse=True)]
    best = ordered[:3]
    if best and len({e['outcome'] for e in best}) == 1:
        opposite = next((e for e in ordered[3:] if e['outcome'] and e['outcome'] != best[0]['outcome']), None)
        if opposite:
            best[-1] = opposite
    return best


def review_facts(ledger):
    data = ledger.summary()
    rows = []
    for row in data['rounds']:
        n = row['round']
        snapshot = ledger.latest('decision_snapshot', n) or {}
        confirmed = [a['op'] for a in row['actions'] if a['verified']]
        if not confirmed:
            continue
        rows.append(dict(round=n, purchases=[p['name'] for p in row['purchases']], actions=dict(Counter(confirmed)),
                         unverified=len(row['actions']) - len(confirmed), plan=snapshot.get('plan'),
                         spent=row['confirmed_spend'], balance=row.get('funds_before_ready'),
                         unexplained=row.get('unattributed_delta'), alerts=row.get('preflight', {}).get('alerts'),
                         remaining=row.get('remaining_before_ready'), reason=row.get('ready_override_reason')))
    return dict(run=ledger.run, rounds=rows, outcome=(data['settlement'] or {}).get('outcome'),
                last_samples=[{k:v for k,v in s.items() if k not in ('window','revision','at','run')}
                              for s in data['battle_samples'][-2:]])


def save_review(ledger, model, note, eligible=True):
    if not model.strip():
        return dict(status='missing_model')
    if not ledger.latest('settlement'):
        return dict(status='not_settled')
    if any(e.get('model') == model and e['event'] == 'reflection' for e in ledger.events):
        return dict(status='already_recorded')
    if any(e.get('model', model) != model for e in ledger.events if e['event'] == 'decision_snapshot'):
        return dict(status='model_mismatch')
    n = note.get('evidence_round')
    fact = next((r for r in review_facts(ledger)['rounds'] if r['round'] == n), None)
    fields = ('situation','choice','observed','hypothesis','alternative','check')
    if type(n) is not int or not fact or any(not isinstance(note.get(k), str) or not note[k].strip() for k in fields):
        return dict(status='invalid_evidence')
    ledger.record('reflection', model=model, evidence_round=n, evidence=fact, eligible=eligible,
                  note={k:note[k][:300] for k in fields})
    return dict(status='recorded', run=ledger.run, evidence_round=n, eligible=eligible)
