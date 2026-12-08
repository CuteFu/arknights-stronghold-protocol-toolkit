"""Replay frozen decision inputs without opening a window or issuing game actions."""
import argparse
from collections import Counter
import json
from pathlib import Path

from acceptance import distribution, events
from deepseek_test import FEATURES, Match, review_input
from planning import opportunities
from simulation import Simulation


def snapshots(path):
    state = None
    for index, event in enumerate(events(path), 1):
        if event.get('event') == 'local':
            result = event['result']
            if event['tool'] == 'observe':
                state = result
            elif event['tool'] == 'apply':
                state = result.get('state')
        if (event.get('event') == 'decision' and event.get('stage') == 'rest'
                and state and state.get('phase') == 'rest' and state.get('shop_open')
                and state.get('round') == event['round'] and state.get('board')):
            yield index, state, event


def audit(path):
    counts = Counter()
    for index, state, event in snapshots(path):
        counts['decisions'] += 1
        choices = opportunities(state, (event.get('context') or {}).get('strategy'))
        actions = event['output'].get('actions', [])
        ops = [a.get('op') for a in actions if isinstance(a, dict)]
        refresh = choices['refresh_balance']
        sale = any(not c['breaks_pair'] and c['can_fund_upgrade_estimate'] for c in choices['sale_options'])
        if refresh is not None and refresh >= 3 and not any(t['affordable'] for t in choices['triple_options']):
            counts['refresh_with_3_left'] += 1
        if sale:
            counts['possible_sale_for_upgrade'] += 1
        counts['suggested_refresh'] += 'refresh' in ops
        counts['suggested_sale'] += 'sell' in ops
        counts['missing_original_context'] += not bool(event.get('context'))
    return counts


def compare(paths, limit, history_only=False):
    match = Match(70)
    match.log = match.log.with_name('replay-' + match.test_id + '.jsonl')
    print(match.log, flush=True)
    samples = [(path.name, line, e) for path in paths for line, _, e in snapshots(path) if e.get('context')]
    if history_only:
        # Freeze the first observation per game and wave before this round's model outputs.
        first = {}
        for sample in samples:
            first.setdefault((sample[0],sample[2].get('round')), sample)
        samples = [s for s in first.values() if s[2]['context'].get('past_matches')]
    if not samples:
        raise ValueError('decision_context_missing')
    step = max(1, len(samples)/limit)
    for i in range(min(len(samples), limit)):
        name, line, e = samples[int(i*step)]
        context = e['context']
        for omitted in ((None, 'history') if history_only else (None, *FEATURES)):
            if omitted == 'review':
                # A review never changes the initial proposal. Its effect is in the live paired records.
                continue
            match.without = omitted
            match.record('replay_source', file=name, line=line, without=omitted)
            try:
                match.simulation = Simulation.from_state(context)
                match.decide(context)
            except (TimeoutError, OSError, json.JSONDecodeError) as error:
                match.record('replay_error', error=str(error))
    return match.log


def compare_reviews(paths, limit):
    match = Match(70)
    match.log = match.log.with_name('review-' + match.test_id + '.jsonl')
    print(match.log, flush=True)
    count = 0
    for path in paths:
        for line, _, e in snapshots(path):
            context = e.get('context')
            acts = e.get('output', {}).get('actions') or []
            if not context or len(acts) != 1 or acts[0].get('op') != 'ready':
                continue
            prompt = review_input(context, e['output'], context['seconds_left'])
            match.record('replay_source', file=path.name, line=line, without=None)
            try:
                match.simulation = Simulation.from_state(context)
                match.decide(prompt, 2.8)
            except (TimeoutError, OSError, json.JSONDecodeError) as error:
                match.record('replay_error', error=str(error))
            count += 1
            if count == limit:
                return match.log
    if not count:
        raise ValueError('no_ready_decisions_with_context')
    return match.log


def comparison_summary(path):
    grouped = {}
    pairs = {}
    for event in events(path):
        if event['event'] == 'replay_source':
            evidence = (event['file'],event['line'])
            key = event.get('without') or 'all'
            current = grouped.setdefault(key, {'ms': [], 'proposals': Counter(), 'invalid_first_op': 0, 'errors': 0})
        elif event['event'] == 'decision':
            current['ms'].append(event['ms'])
            actions = event['output'].get('actions') or []
            ops = [a.get('op') for a in actions if isinstance(a, dict)]
            if key in ('all','history'):
                pairs.setdefault(evidence, {})[key] = actions
            current['proposals'].update(ops)
            current['invalid_first_op'] += not ops or ops[0] not in event['context']['available_actions']
        elif event['event'] == 'replay_error':
            current['errors'] += 1
    for data in grouped.values():
        data['ms'] = distribution(data['ms'])
    valid = [pair for pair in pairs.values() if set(pair)=={'all','history'}]
    if valid:
        grouped['history_pairs'] = dict(n=len(valid), changed_actions=sum(p['all']!=p['history'] for p in valid),
            changed_first=sum(p['all'][:1]!=p['history'][:1] for p in valid),
            missing=len(pairs)-len(valid))
    return grouped


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('logs', nargs='+', type=Path)
    group = parser.add_mutually_exclusive_group()
    group.add_argument('--compare', action='store_true', help='send frozen contexts to the configured DeepSeek API')
    group.add_argument('--history-pairs', action='store_true', help='compare the same held-out positions with and without retrieved examples')
    group.add_argument('--reviews', action='store_true', help='ask the same model to review recorded ready decisions')
    parser.add_argument('--limit', type=int, default=30)
    args = parser.parse_args()
    if args.limit < 1:
        parser.error('limit must be positive')
    if args.reviews:
        result = comparison_summary(compare_reviews(args.logs, args.limit))
    elif args.compare or args.history_pairs:
        result = comparison_summary(compare(args.logs, args.limit, args.history_pairs))
    else:
        result = {str(p): audit(p) for p in args.logs}
    print(json.dumps(result, ensure_ascii=False, indent=2))
