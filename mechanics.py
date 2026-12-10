"""Read-only calculations from season trait text and observed shop state."""
from collections import Counter
from functools import lru_cache
from itertools import combinations
import re
import json
from pathlib import Path


@lru_cache(maxsize=1)
def shop_data():
    data = json.loads((Path(__file__).parent/'assets/shop.json').read_text('utf8'))
    return data if data.get('revision') == SEASON['assistant_revision'] else {}


def shop_slots(simulation, level):
    row = shop_data().get(simulation.mode, {}).get(str(level))
    return sum(row.values()) if row else None


def refund_for(name, elite=False):
    tier = units().get(name, {}).get('tier')
    return shop_data().get('sale_base', {}).get(str(tier), {}).get('elite' if elite else 'normal')

from routes import SEASON, assistant_data
from round_ledger import ordinary_copies


@lru_cache(maxsize=1)
def units():
    return {u['name']: u for u in assistant_data('operators')['operators']}


def affiliations(name):
    u = units().get(name, {})
    return set(u.get('coreCovenants', []) + u.get('additionalCovenants', []))


def triggers(name, elite=False):
    data = units().get(name, {}).get('elite' if elite else 'normal') or {}
    for trait in data.get('traits', []):
        text = trait.get('traitDescription', '')
        for match in re.finditer(r'<([^>]+)>([^<]*)', text):
            yield match[1], match[2].strip(' ；\n')


def acquisition(name, level):
    """Parse unconditional acquisition amounts only. Variable effects retain the full condition."""
    delta = Counter()
    notes = []
    for event, text in triggers(name):
        if event != '获得时':
            continue
        notes.append(text)
        own = re.fullmatch(r'自身所属盟约层数\+(\d+)（无需激活盟约）', text)
        dynamic = re.fullmatch(r'获得等同于当前调度中心等级的【([^】]+)】层数', text)
        if own:
            delta.update({bond: int(own[1]) for bond in affiliations(name)})
        elif dynamic and level is not None:
            delta[dynamic[1]] += level
        else:
            for part in text.split('，'):
                flat = re.fullmatch(r'((?:【[^】]+】)+)层数\+(\d+)', part)
                if flat:
                    delta.update({bond: int(flat[2]) for bond in re.findall('【([^】]+)】', flat[1])})
    return dict(delta), notes


def actor_profiles(board, layers):
    profiles = assistant_data('operator_profiles')['operators']
    result = {}
    for placement in board:
        name = placement['unit']
        profile = profiles.get(name, {})
        prefix = 'elite' if placement.get('elite') else 'normal'
        stats = profile.get(prefix+'Stats') or {}
        result[placement['tile']] = dict(unit=name, rank=prefix, equipment=placement.get('equipment', []),
            catalog_stats={k:stats.get(k) for k in ('atk','hp','def','interval','aspd','block')},
            skill=profile.get(prefix+'Skill'), triggers=list(triggers(name, prefix=='elite')),
            observed_layers={key:layers.get(key) for key in sorted(affiliations(name))})
    return result


def mechanism_index():
    rows = {}
    for name, unit in units().items():
        amounts, notes = acquisition(name, None)
        events = {}
        for form in ('normal', 'elite'):
            events[form] = list(triggers(name, form == 'elite'))
        has_text = any((unit.get(form) or {}).get('traits') for form in events)
        status = 'conditional_amount' if amounts or any('调度中心等级' in n for n in notes) else (
            'text_only' if has_text else 'no_trait_text')
        profile = assistant_data('operator_profiles')['operators'].get(name, {})
        extra = assistant_data('codex_extra')['operators'].get(name, {})
        rows[name] = dict(char_id=extra.get('charId'), equipment_slots=extra.get('equipSlots'),
                          rotated_out=name in SEASON.get('rotated_out', []), affiliations=sorted(affiliations(name)), profile={k: profile.get(k) for k in
                          ('normalRange','eliteRange','normalSkill','eliteSkill')}, status=status, events=events, tier=unit.get('tier'), evidence='catalog_pending_live')
    return dict(revision=SEASON['assistant_revision'], season=SEASON['season'], source='operators.json',
                counts=dict(Counter(row['status'] for row in rows.values())), rows=rows)


def layer_trades(view, disabled=()):
    board = view['board']
    engines = []
    for p in board['placements']:
        for event, text in triggers(p['unit'], p.get('elite', False)):
            if '每获得过一名干员' in text:
                engines.append(dict(unit=p['unit'], tile=p['tile'], event=event, condition=text))
    result = []
    roster = [p['unit'] for p in board['placements']]
    current = bond_state(roster,disabled)
    bench = sum(board['tracked_reserves'].values())
    for card in view['shop']:
        name, price = card.get('name'), card.get('cost')
        if name not in units():
            continue
        delta, notes = acquisition(name, view.get('shop_level'))
        copies = ordinary_copies(board, name)
        refund = refund_for(name) if copies < 2 and price is not None and not view.get('free_recruit') else None
        net = price-refund if refund is not None else None
        available = {k: v for k, v in delta.items() if k not in disabled}
        funds = view.get('funds')
        base_bonds = affiliations(name) & current.keys()
        distances = {b: max(0,current[b]['gap'] - int(name not in roster)) for b in sorted(base_bonds)}
        result.append(dict(id=f"r{view['round']}-v{view.get('state_rev')}-s{card['slot']}-{name}", slot=card['slot'], unit=name,
                           state_rev=view.get('state_rev'), alternatives=['keep','skip','replace','resell_if_verified'],
                           on_field_gap=distances, bench_space_before_estimate=max(0,10-bench),
                           cost=price, affordable=funds >= price if None not in (funds, price) else None,
                           on_acquire=notes, base_layers=available or None, disabled=sorted(set(delta)&set(disabled)),
                           ordinary_copies=copies, merge_risk=copies >= 2, pair_on_keep=copies == 1,
                           refund_estimate=refund, net_cost_estimate=net,
                           resale_result=('unknown' if net is None else 'gain' if net<0 else 'free' if net==0 else 'cost'),
                           layer_limit=None, extra_income=None,
                           layers_per_gold={b: round(v/net, 2) for b, v in available.items()}
                           if available and net is not None and net > 0 else None))
    return dict(layer_trades=result, conditional_acquire_effects=engines,
                layer_basis='operators.json 获得时基础值，变动倍率、层数上限与回合末条件另核。出售前须复核合并、候补实例与实际返还。')


def bond_state(names, disabled=()):
    thresholds = {b['name']: b['activateCount'] for b in assistant_data('covenants')['covenants']}
    counts = Counter(b for n in set(names) for b in affiliations(n) if b not in disabled)
    return {b: dict(count=counts[b], threshold=t, gap=max(0, t-counts[b]))
            for b, t in thresholds.items() if b not in disabled}


def compare_lineup(view, remove=(), add=(), disabled=()):
    board = {p['tile']: p['unit'] for p in view['board']['placements']}
    if len(set(remove)) != len(remove) or not set(remove) <= board.keys():
        raise ValueError('unknown_or_duplicate_source')
    if any(name not in units() for name in add):
        raise ValueError('unknown_operator')
    names = [name for tile, name in board.items() if tile not in remove] + list(add)
    before, after = bond_state(board.values(), disabled), bond_state(names, disabled)
    changed = {b: dict(before=before[b], after=v) for b, v in after.items() if before[b] != v}
    profiles = assistant_data('operator_profiles')['operators']
    from defense import hits_air, is_healer
    def roles(group):
        known = [profiles[n] for n in group if n in profiles]
        return dict(healers=sum(map(is_healer,known)), air_estimate=sum(map(hits_air,known)),
                    block_estimate=sum(p.get('blockCount') or 0 for p in known if p.get('position')=='近战'),
                    unknown=[n for n in group if n not in profiles])
    effects = assistant_data('covenant_effects')['covenants']
    return dict(state_rev=view.get('state_rev'), changed=changed, roles_before=roles(list(board.values())),
                roles_after=roles(names), effects={b:effects.get(b) for b in changed}, unknown_units=sorted(set(names)-units().keys()),
                activated=[b for b in changed if before[b]['gap'] and not after[b]['gap']],
                lost=[b for b in changed if not before[b]['gap'] and after[b]['gap']],
                fits_capacity=len(add) <= view['remaining'] + len(remove) if view.get('remaining') is not None else None,
                basis='不同在场干员的基础盟约。临时效果、转职和特殊计数需另核，假设阵容仅供比较。')


def lineup_options(view, disabled=()):
    board = view['board']
    existing = {p['unit'] for p in board['placements']}
    current = bond_state(existing, disabled)
    available = set(board['tracked_reserves']) | {c.get('name') for c in view['shop']}
    candidates = sorted((available & units().keys()) - existing)
    near = {}
    for b, row in current.items():
        if row['gap'] not in (1, 2):
            continue
        members = [n for n in candidates if b in affiliations(n)]
        if len(members) >= row['gap']:
            near[b] = dict(row, member_sets=list(combinations(members, row['gap'])))
    return dict(candidate_count=len(candidates), combinations_shown=sum(len(v['member_sets']) for v in near.values()),
                active_base=[k for k, v in current.items() if not v['gap']], near_threshold=near,
                basis='候补和商店可见的不同成员。须检查费用、容量、转职、被替换者及禁用状态。')
