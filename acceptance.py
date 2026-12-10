"""Summarize local match logs without starting a game or calling an API."""
import argparse
from simulation import Simulation
from collections import Counter
import json
import math
from pathlib import Path
from statistics import mean
from datetime import datetime


def distribution(values):
    data = sorted(values)
    if not data:
        return {'n': 0}
    stats = {'n': len(data), 'mean': round(mean(data), 2), 'max': data[-1]}
    for p in (50, 95, 99):
        stats[f'p{p}'] = data[math.ceil(len(data)*p/100)-1]
    return stats


def events(path):
    with path.open(encoding='utf-8') as stream:
        for line in stream:
            if line.strip():
                yield json.loads(line)


def round_times(path, rows):
    rest = {e['round']: e['seconds'] for e in rows if e['event'] in ('round_end', 'round_end_correction')}
    combat = {e['round']: e for e in rows if e['event'] == 'combat_seen'}
    run = next((e.get('run') for e in rows if e['event'] == 'match_bound'), None)
    ledger = path.with_name('round-ledger.jsonl')
    delayed = {n for n in combat if n in rest and combat[n]['seconds']-rest[n] > 6}
    corrections = {}
    if run and delayed and ledger.is_file():
        for event in events(ledger):
            n = event.get('round')
            if (event.get('run') != run or n not in delayed or event.get('op') != 'confirm_ready'
                    or not event.get('verified')):
                continue
            gap = datetime.fromisoformat(combat[n]['at'])-datetime.fromisoformat(event['at'])
            confirmed = round(combat[n]['seconds']-gap.total_seconds(), 2)
            if rest[n] + .5 < confirmed <= combat[n]['seconds']:
                corrections[n] = dict(original=rest[n], confirmed=confirmed, evidence=event['request_id'])
                rest[n] = confirmed
    return rest, {n: e['seconds'] for n, e in combat.items()}, corrections


def provenance(rows, require_review=True):
    decisions = [r for r in rows if r['event'] == 'decision']
    models = {r.get('model') for r in decisions}
    ids = {r['decision_id'] for r in decisions if r.get('decision_id')}
    requests = [r for r in rows if r['event'] == 'action_request']
    receipts = {r['request_id']:r for r in rows if r['event'] == 'action_receipt'}
    missing = [r['request_id'] for r in requests if r['request_id'] not in receipts]
    unknown = [r for r in requests if r.get('actor') != 'mechanical' and
               (r.get('actor') != 'model' or r.get('decision_id') not in ids)]
    opening = next((r for r in rows if r['event']=='opening_audit'), {})
    diagnostics = []
    if opening.get('origin') != 'menu' or set(opening.get('confirmed', [])) != {'intel','strategy','roster'}:
        diagnostics.append('opening_incomplete')
    if not requests or missing or unknown or len(models) != 1 or None in models:
        diagnostics.append('decision_origin_unverified')
    if any(e['event'] in ('stopped','round_resume','ready_fallback','manual_intervention') for e in rows):
        diagnostics.append('intervention_or_resume')
    if not any(e['event']=='settlement' for e in rows):
        diagnostics.append('no_settlement')
    if require_review and not any(e['event']=='reflection' and e.get('status')=='recorded' and e.get('eligible') for e in rows):
        diagnostics.append('review_ineligible' if any(e['event']=='reflection' and e.get('status')=='recorded'
                                                       for e in rows) else 'no_model_review')
    settings = [e for e in rows if e['event']=='settings']
    if len(settings)!=1 or not settings[0].get('build'):
        diagnostics.append('build_or_resume')
    started = {r['round'] for r in rows if r['event']=='round_begin'}
    ready = {r['round'] for r in requests if r.get('actor')=='model' and any(
        a.get('op')=='ready' for a in receipts.get(r['request_id'],{}).get('completed', []))}
    if not started or started-ready or started != set(range(1, max(started)+1)):
        diagnostics.append('ready_origin_unverified')
    if any(e.get('status')=='unverified_exception' for e in receipts.values()):
        diagnostics.append('unverified_input')
    return dict(autonomous=not diagnostics, issues=diagnostics, opening=opening,
                actors=Counter(r.get('actor','unknown') for r in requests), missing_receipts=missing,
                unverified_decisions=len(unknown), submitted=sum(len(r['actions']) for r in requests),
                confirmed=sum(len(r.get('completed',[])) for r in receipts.values()),
                history_shown=sum(bool(e.get('context',{}).get('past_matches')) for e in decisions),
                history_references=sum(bool(e.get('output',{}).get('history_refs')) for e in decisions))


def accounting(path, rows, simulation):
    from round_ledger import RoundLedger
    run = next((e['run'] for e in rows if e['event']=='match_bound'), None)
    file = path.with_name('round-ledger.jsonl')
    if not run or not file.is_file():
        return {}
    ledger = RoundLedger(path.with_name('absent-read-only-ledger'), [], simulation)
    ledger.run = run
    ledger.events = [e for e in events(file) if e.get('run')==run and e.get('mode_id', simulation.id)==simulation.id]
    strategy = next((e['strategy'].get('name') for e in rows if e['event']=='strategy_confirmed'), None)
    summary = ledger.summary()
    by_round = {}
    for r in summary['rounds']:
        n = r['round']
        balance = r.get('funds_before_ready')
        if balance is None:
            reason = 'interrupted' if any(e['event']=='stopped' for e in rows) else 'unknown'
        elif not balance:
            reason = 'spent'
        elif strategy == '利滚利' and n<simulation.leader:
            reason = 'carry'
        elif strategy and any(e.get('round')==n and e['event']=='ready_review' and e.get('reason') for e in rows):
            reason = 'accepted_expiry'
        else:
            reason = 'unknown'
        scout = r.get('wave_scout',{})
        by_round[n] = dict(combat=r.get('combat'), entry=r['funds_on_entry'],spent=r['confirmed_spend'],sale_income=r['sale_income'],
            balance=balance, unused=reason, purchases=r['purchases'], mystery_delta=r.get('unattributed_delta'),
            scout=scout.get('status'), panel_closed=scout.get('panel_closed'), alerts=r.get('preflight',{}).get('alerts',[]))
    timing = [e for e in ledger.events if e['event']=='timing']
    calls = [c for e in timing for c in e.get('ocr', []) if 'ms' in c]
    paired = [e for e in ledger.events if e['event']=='effect_layers']
    return dict(run=run, rounds=by_round, layer_audit=summary['layer_audit'],
                paired_reads=len(paired), paired_with_delta=sum(bool(e.get('delta')) for e in paired),
                paired_ms=distribution(e['read_ms'] for e in paired),
                capture_ms=distribution(e['capture_ms'] for e in timing),
                recognition_ms=distribution(e['recognition_ms'] for e in timing),
                ocr_ms=distribution(c['ms'] for c in calls if not c.get('hit')),
                ocr_cached=sum(bool(c.get('hit')) for c in calls),
                shop_ms=distribution(e['elapsed_ms'] for e in timing if e.get('shop_open')),
                reflection=ledger.latest('reflection'), unused=Counter(r['unused'] for r in by_round.values()))


def diagnostics(rows):
    """Separate submitted batches, input attempts and verified outcomes."""
    receipts = {r['request_id']: r for r in rows if r['event'] == 'action_receipt'}
    ops = {}
    times = {}
    slow = []
    current = None
    for e in rows:
        kind = e['event']
        if kind in ('round_begin', 'round_resume'):
            current = e['round']
        if kind == 'action_request':
            receipt = receipts.get(e['request_id'], {})
            confirmed = {c['index']: c.get('op') for c in receipt.get('completed', []) if 'index' in c}
            error = receipt.get('failure')
            if not isinstance(error, dict):
                error = {}
            for i, action in enumerate(e['actions']):
                op = action['op']
                counter = ops.setdefault(op, Counter())
                counter['submitted'] += 1
                if confirmed.get(i) == op:
                    counter['confirmed'] += 1
                elif i == error.get('index'):
                    counter['blocked' if error.get('stage')=='before_input' else 'failed_or_unverified'] += 1
                elif error.get('index') is not None and i > error['index']:
                    counter['skipped_suffix'] += 1
                else:
                    counter['unknown'] += 1
        if 'ms' in e and kind in ('local', 'decision', 'scan_bench', 'layer_time'):
            label = e.get('tool') or e.get('stage') or kind
            times.setdefault(label, []).append(e['ms'])
            if e['ms'] >= 5000:
                result = e.get('result') or {}
                slow.append(dict(at=e['at'], round=e.get('round', current), stage=label, ms=e['ms'],
                                 actions=[a.get('op') for a in result.get('completed', [])]
                                         if isinstance(result, dict) else []))
    return dict(by_operation=ops, timing_ms={k:distribution(v) for k,v in times.items()},
                slow_calls=slow, repeats_blocked=sum(e['event']=='repeat_blocked' for e in rows),
                corrections_blocked=sum(e['event']=='correction_blocked' for e in rows))


def report(path):
    rows = list(events(path))
    simulation = Simulation.from_state(next((e for e in rows if e['event'] == 'settings'), {}))
    start = {e['round'] for e in rows if e['event'] in ('round_begin', 'round_resume')}
    rest, combat, corrections = round_times(path, rows)
    calls = [e for e in rows if e['event'] == 'decision' and e.get('stage') == 'rest']
    review = [e for e in rows if e['event'] == 'decision' and e.get('stage') == 'review']
    states = [r.get('state', r) for e in rows if e['event'] == 'local'
              and isinstance((r := e['result']), dict) and e['tool'] in ('observe', 'apply')]
    shop_calls = [e for e in rows if e.get('tool') == 'observe' and e['result'].get('phase') == 'rest'
                  and e['result'].get('shop_open')]
    levels = [s for s in states if s.get('shop_level')]
    completed = Counter()
    failed = Counter()
    for e in rows:
        if e.get('tool') != 'apply':
            continue
        result = e['result']
        completed.update(a['op'] for a in result.get('completed', []))
        if result.get('status') != 'ok':
            failure = result.get('failure')
            failed[failure.get('reason', result.get('status')) if isinstance(failure, dict) else result.get('status')] += 1
    ready = [e for e in rows if e['event'] == 'ready_review']
    pauses = [e for e in rows if e['event'] == 'focus_restored']
    first = next((e for e in rows if e['event'] == 'round_begin'), None)
    opening = None
    if first and rows[0].get('at') and isinstance(rows[0]['at'], str):
        opening = round((datetime.fromisoformat(first['at']) - datetime.fromisoformat(rows[0]['at'])).total_seconds(), 2)
    settlement = next((e for e in reversed(rows) if e['event'] == 'settlement'), None)
    if (settlement and settlement.get('outcome') == 'completed'
            and not simulation.is_leader(settlement.get('rounds_cleared'))):
        evidence = path.with_suffix('.png')
        if evidence.is_file():
            import cv2
            from recognition import Observer
            final = Observer(simulation).observe(cv2.imread(str(evidence)))
            if final.get('outcome') == 'completed' and simulation.is_leader(final.get('rounds_cleared')):
                settlement = dict(settlement, raw_rounds=settlement.get('rounds_cleared'), rounds_cleared=final['rounds_cleared'],
                                  corrected_from=evidence.name)
    settings = next((e for e in rows if e['event']=='settings'), {})
    cohort = [settings.get(k) for k in ('build','revision','model','temperature','budget','without','prompt_version','thinking','allow_ready_fallback','style','focus')]
    return {**simulation.info(), 'cohort': cohort, 'diagnostics': diagnostics(rows), 'accounting': accounting(path, rows, simulation),
            'action_ms': distribution(a['duration_ms'] for r in rows if r['event']=='action_receipt'
                                      for a in r.get('completed',[]) if 'duration_ms' in a),
            'ocr_and_observe_ms': distribution(e['result']['recognition_ms'] for e in rows if e.get('tool')=='observe'
                                               and 'recognition_ms' in e['result']),
            'context_bytes': distribution(len(json.dumps(e['context'],ensure_ascii=False).encode()) for e in calls if e.get('context')), 'provenance': provenance(rows), 'file': path.name, 'opening_seconds': opening, 'focus_pauses': len(pauses),
            'ready_context': {e['round']: {'remaining': e.get('remaining'), 'reason': e.get('reason')} for e in ready}, 'rounds_started': len(start),
            'prepare_corrections': corrections, 'prepare_by_round': rest, 'combat_by_round': combat,
            'prepare_seconds': distribution(rest.values()), 'combat_seconds': distribution(combat.values()),
            'within_70s': sum(combat.get(n, math.inf) <= 70 for n in start),
            'missing_combat': sorted(start-combat.keys()), 'leader_seconds': combat.get(simulation.leader), 'core_seconds': combat.get(15),
            'max_shop_level': max((s['shop_level'] for s in levels), default=None),
            'first_level_six_round': next((s.get('round') for s in levels if s['shop_level'] == 6), None),
            'shop_observation_ms': distribution(e['ms'] for e in shop_calls),
            'shop_cards': Counter(len(e['result']['shop']) for e in shop_calls),
            'free_recruit_observations': sum(bool(e['result'].get('free_recruit')) for e in shop_calls),
            'review_ms': distribution(d['ms'] for d in review),
            'review_timeouts': sum(e['event'] == 'review_timeout' for e in rows),
            'repeats_blocked': sum(e['event'] == 'repeat_blocked' for e in rows),
            'decisions_ms': distribution(d['ms'] for d in calls),
            'bench_ms': distribution(r['ms'] for r in rows if r['event'] == 'scan_bench'),
            'layers_ms': distribution(r['ms'] for r in rows if r['event'] == 'layer_time'),
            'proposals': Counter(a.get('op') for d in calls for a in d['output'].get('actions', []) if isinstance(a, dict)),
            'verified': completed, 'input_failures': failed,
            'rejected': Counter(e.get('reason') for e in rows if e['event'] == 'plan_feedback'),
            'fallback_reasons': Counter(e.get('reason', 'unknown') for e in rows if e['event'] == 'ready_fallback'),
            'fallback_rounds': sorted({e['round'] for e in rows if e['event'] == 'ready_fallback'}),
            'stops': [e['error'] for e in rows if e['event'] == 'stopped'],
            'settlement': settlement}


def campaign(paths):
    if len({p.resolve() for p in paths}) != len(paths):
        raise ValueError('duplicate_campaign_path')
    results = [report(path) for path in paths]
    if len({r['mode_id'] for r in results}) > 1:
        raise ValueError('campaign_requires_same_mode_and_level')
    starts = sum(r['rounds_started'] for r in results)
    ended = [r['settlement'] for r in results if r['settlement']]
    before = [sec for r in results for sec in r['prepare_by_round'].values()]
    after = [sec for r in results for sec in r['combat_by_round'].values()]
    leaders = [r['leader_seconds'] for r in results if r['leader_seconds'] is not None]
    within = sum(r['within_70s'] for r in results)
    autonomous = sum(r['provenance']['autonomous'] for r in results)
    runs = {r['accounting'].get('run') for r in results}
    fixed = None not in runs and len(runs)==len(results) and len({tuple(r['cohort']) for r in results}) == 1 and all(r['cohort'][0] for r in results)
    qualified = fixed and len(results)>=10 and starts>=60 and len(leaders)>=5 and len(before)>=60
    passed = qualified and autonomous>=.9*len(results) and distribution(before)['p95']<=65 and within>=.95*starts
    return dict(autonomous=autonomous, fixed_build=fixed,
                verdict='pass' if passed else 'fail' if qualified else 'insufficient_or_mixed',
                ordinary=distribution(t for r in results for n,t in r['combat_by_round'].items()
                                      if n not in (r['leader_round'],15)),
                core=distribution(r['core_seconds'] for r in results if r['core_seconds'] is not None),
                mode_id=results[0]['mode_id'] if results else None, games=len(results), settled=len(ended), wins=sum(e['outcome']=='completed' for e in ended),
                stopped_logs=sum(bool(r['stops']) for r in results),
                uninterrupted=sum(bool(r['settlement']) and not r['stops'] for r in results),
                uninterrupted_without_fallback=sum(bool(r['settlement']) and not r['stops'] and not r['fallback_rounds']
                                                   for r in results),
                fallback_reasons=sum((r['fallback_reasons'] for r in results), Counter()),
                missing_combat=sum(len(r['missing_combat']) for r in results),
                cleared=distribution(e['rounds_cleared'] for e in ended if e['rounds_cleared'] is not None),
                rounds=starts, within_70s=within, fraction=round(within/starts, 4) if starts else None,
                fallback_rounds=sum(len(r['fallback_rounds']) for r in results),
                prepare=distribution(before), combat=distribution(after), leaders=distribution(leaders),
                actions=sum((r['verified'] for r in results), Counter()))


def ladder(paths):
    results = [report(path) for path in paths]
    table = []
    for level in range(1,11):
        rows = [r for r in results if r['level']==level and r['mode']=='standard']
        table.append(dict(level=level, attempts=len(rows), games_started=sum(bool(r['rounds_started']) for r in rows),
                          max_round=max((n for r in rows for n in r['prepare_by_round']),default=None),
                          wins=sum((r['settlement'] or {}).get('outcome')=='completed' for r in rows),
                          autonomous=sum(r['provenance']['autonomous'] for r in rows),
                          within_70=sum(r['within_70s'] for r in rows), started_rounds=sum(r['rounds_started'] for r in rows),
                          stops=[s for r in rows for s in r['stops']], files=[r['file'] for r in rows]))
    return table


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('logs', type=Path, nargs='+')
    group = parser.add_mutually_exclusive_group()
    group.add_argument('--ladder', action='store_true')
    group.add_argument('--campaign', action='store_true')
    args = parser.parse_args()
    result = campaign(args.logs) if args.campaign else ladder(args.logs) if args.ladder else [report(p) for p in args.logs]
    print(json.dumps(result, ensure_ascii=False, indent=2))
