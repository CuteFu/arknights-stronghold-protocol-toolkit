"""Shared game facts and choices for a single decision maker."""
import re
from collections import Counter, defaultdict
from functools import lru_cache

from routes import assistant_data
from mechanics import shop_slots, refund_for, layer_trades, lineup_options
from simulation import Simulation

GUIDANCE = """remaining是剩余部署名额，seconds_left才是本轮剩余秒数。极速模拟默认每轮开战即清空剩余资金。只有利滚利允许继承，且至少留5金下轮才有额外1金。第9轮是最终战。
满员只限制新增部署。仍可刷新找装备、三连或用swap换下低贡献干员。比较refresh_option与当前来牌；可放弃刷新，取舍应结合剩余时间、会损失的商品和可追目标。
满部署可按coverage.boss_moves直接前移输出，也可先retreat再向其他空格部署，优先考虑当前地图可用且覆盖领袖的前排格。
比较升级、补强、刷新和主动出售筹资。资金将清空时考虑刷新、购买对子或装备，接受无可用收益时的余额。商店无用时考虑刷新并留出购卡费。free_refresh为真时可用refresh、max_cost=0免费换牌。
差少量资金可卖闲置候补后升店。注意保留对子、叠层与领袖输出。三连要计入免费招募收益。
已有空位时优先补有效战力。比较换人前后的对空、治疗、阻挡和领袖接敌时间。
建议可以放弃。可在顶层返回plan更新未来三轮的目标、存钱用途、追三连和改变计划的条件。
领袖轮preflight为needs_review时，检查覆盖告警并调整；确实接受风险时可在ready动作填override_reason说明取舍。禁止重复上次被拒的动作。若本轮已有相同的成功换人记录，想要换回须说明新收益并附override_reason。可单独发retreat、rotate、move或swap_field，均需tile、expected_unit。
移动与互换还需destination，互换需expected_displaced_unit，转向需facing。撤下重放可能影响叠层。
主动策略单独提交use_strategy，effect填策略名，max_cost填支出上限，指定场上目标用tile和expected_unit，商店目标用slot和expected_unit。已确认物品可单独提交use_item，包含effect正式名、item_slot、tile和expected_unit。
plan请简述核心、目标店级和轮次、追三连与出售名单、叠层对象、留钱用途、关底站位及改道条件。若准备开战时仍有机会，请给出具体取舍理由。"""


def guidance(simulation):
    if simulation.mode == 'speed':
        return GUIDANCE
    extra = '若触发隐秘核心还有第15轮，按实际画面判断。' if simulation.core else ''
    return GUIDANCE.replace('极速模拟', '标准模拟').replace('第9轮是最终战。', '第14轮为领袖战。' + extra)


@lru_cache(maxsize=1)
def equipment():
    entries = assistant_data('equipment')
    extra = assistant_data('codex_extra')['equipment']
    categories = assistant_data('equipment_categories')['categories']
    modifiers = assistant_data('equipment_effects')
    bonds = {v: k for k, v in assistant_data('covenant_ids').items()}
    approved = set(entries['manualJobChangeEquipments'])
    result = {}
    for item in entries['equipment']:
        name = item['name']
        effect = item['normal']['effectDescription']
        bond = bonds.get(extra.get(name, {}).get('transformBond'))
        combination = re.search('与“([^”]+)”同时持有则组合为“([^”]+)”', effect)
        result[name] = dict(name=name, tier=item['tier'], effect=effect,
                            source='equipment.json', available_in_speed=None,
                            categories=categories.get(name, []), modifiers=modifiers.get(name),
                            combination=combination.groups() if combination else None,
                            target='同一携带者' if combination or name == '变形同构体' else '我方干员',
                            support={'投机骰子': 'choice_uncalibrated', '信标': 'target_loss_unverified',
                                     '雪祀之衣': 'equipped_live'}.get(name, 'pending_live_verification'),
                            elite=item['elite'].get('effectDescription') or None,
                            consumed='销毁' in effect, transform=bond,
                            paired_source_match=bool(bond and name in approved))
    return result


def item_info(name, paired=None):
    if name in ('转职球', '异变同构体'):
        name = '变形同构体'
    item = equipment().get(name)
    if not item:
        return None
    info = item.copy()
    if item['combination']:
        component, product = item['combination']
        info['recipe'] = {'components': [name, component], 'product': product,
                          'effect': equipment().get(product, {}).get('effect')}
    if name == '变形同构体':
        info['aliases'] = ['转职球', '异变同构体']
        info['usage'] = '同一干员需携带配套装备，核对天赋栏、已有盟约和本局禁用状态后再统计额外盟约。'
        info['pairs'] = {k: {'bond': v['transform'], 'matched': v['paired_source_match'],
                             'other_effect': v['effect']} for k, v in equipment().items()
                         if v['transform'] and (not paired or k == paired)}
    return info


def transformation_options(board, inventory, disabled=()):
    names = {item.get('name') for item in inventory}
    if '变形同构体' not in names:
        return []
    units = {u['name']: u for u in assistant_data('operators')['operators']}
    thresholds = {b['name']: b['activateCount'] for b in assistant_data('covenants')['covenants']}
    active = {}
    for p in board['placements']:
        unit = units.get(p['unit'], {})
        active[p['tile']] = set(unit.get('coreCovenants', []) + unit.get('additionalCovenants', []))
    result = []
    for name in sorted(filter(None, names)):
        item = equipment().get(name, {})
        bond = item.get('transform')
        if not bond:
            continue
        count = len({p['unit'] for p in board['placements'] if bond in active[p['tile']]})
        eligible = [p['tile'] for p in board['placements'] if bond not in active[p['tile']] and p['unit'] in units]
        threshold = thresholds.get(bond)
        result.append(dict(pair=name, bond=bond, candidates=eligible, current=count, threshold=threshold,
                           disabled=bond in disabled, sources_agree=item['paired_source_match'],
                           could_activate=bool(eligible and item['paired_source_match'] and bond not in disabled
                                               and threshold == count+1),
                           other_effect=item['effect'], cost='占用同一干员两件装备位置，需核对天赋栏'))
    return result


def opportunities(view, strategy=None, disabled=()):
    board = view['board']
    funds = view.get('funds')
    reserves = board['tracked_reserves']
    counts = Counter(reserves)
    counts.subtract(board.get('elite_reserves', {}))
    counts.update(p['unit'] for p in board['placements'] if not p.get('elite'))
    offers = defaultdict(list)
    items = {}
    for card in view['shop']:
        name = card.get('name')
        if name in equipment():
            items[name] = item_info(name)
            items[name].pop('modifiers', None)
        elif name and card.get('cost') is not None:
            offers[name].append((card['cost'], card['slot']))
    triples = []
    for name, cards in offers.items():
        need = 3-counts[name]
        if 0 < need <= len(cards):
            chosen = sorted(cards)[:need]
            price = sum(c[0] for c in chosen)
            triples.append(dict(unit=name, slots=[c[1] for c in chosen], price=price,
                                affordable=funds is not None and funds >= price,
                                expected_reward='晋级并检查免费招募'))
    cost = view.get('upgrade_cost')
    refresh = 0 if view.get('free_refresh') else view.get('refresh_cost')
    level = view.get('shop_level')
    gap = max(0, cost-funds) if None not in (cost, funds, level) and level < 6 else None
    sales = [{'unit': name, 'copies': count, 'breaks_pair': counts[name] == 2,
              'elite': bool(board.get('elite_reserves', {}).get(name)),
              'minimum_income_for_upgrade': gap,
              'estimated_balance': funds+refund_for(name) if funds is not None and refund_for(name) is not None else None,
              'can_fund_upgrade_estimate': gap is not None and 0 < gap <= (refund_for(name) or 0)} for name, count in reserves.items() if count]
    income = assistant_data('round_income')['default']
    n = view['round']
    refreshable = not view.get('free_recruit') and None not in (refresh, funds) and funds >= refresh
    simulation = Simulation.from_state(view)
    upcoming = range(n+1, min(n+4, simulation.leader+1))
    speed = simulation.mode == 'speed'
    forecast = [min(i+5, 11) if speed else income.get(str(i)) for i in upcoming]
    carry = n < simulation.leader and (strategy or {}).get('name') == '利滚利'
    roll = None
    if refreshable and 'refresh' in view.get('available_actions', ()):
        roll = {'action': {'op': 'refresh', 'max_cost': refresh}, 'funds_after': funds-refresh,
                'funds_expiring_if_ready': 0 if carry else funds, 'draw_probability': None,
                'targets': ['可用装备', '三连', '换下低贡献干员'] if view.get('remaining') == 0 else ['补空位', '三连', '可用装备'],
                'replaced_offers': sorted(offers) + sorted(items)}
    reserve_prices = {0, 1, 2, 3} | {p['cost'] for p in view['shop'] if p.get('cost') is not None}
    rolls = {str(price): (funds-price)//refresh for price in sorted(reserve_prices)
             if refresh and funds is not None and price <= funds and not view.get('free_recruit')
             and 'refresh' in view.get('available_actions', ())}
    return {**layer_trades(view, disabled), 'lineup': lineup_options(view, disabled),
            'rolls_by_reserved_gold': rolls,
            'upgrade': dict(current=level, next_level=level+1 if level and level < 6 else None, cost=cost,
                            balance_after=funds-cost if gap == 0 else None, tier_odds=None,
                            next_normal_slots=shop_slots(simulation, level+1) if level else None,
                            source='shopLevelDataDict', missing='tier_probabilities'),
            'free_refresh': view.get('free_refresh', False) or bool(roll and refresh == 0), 'expires_on_ready': not carry, 'carry_interest_threshold': 5 if carry else None,
            'triple_options': triples, 'sale_options': sales, 'refresh_option': roll,
            'sale_income_source': 'shopCharChessInfoData 基础返还，精锐和加成以实际到账为准',
            'refresh_loses': sorted(offers) + sorted(items) if refreshable else [],
            'max_rolls_keep_three_coins': max(0, (funds-3)//refresh) if refreshable and refresh > 0 else None,
            'target_pairs': sorted(n for n, count in counts.items() if count == 2),
            'refresh_balance': funds-refresh if funds is not None and refresh is not None and funds >= refresh
                               and not view.get('free_recruit') else None,
            'upgrade_shortfall': gap, 'shop_items': items,
            'future_income': forecast,
            'optional_core': simulation.core and n == simulation.leader,
            'income_basis': '极速模拟历史实收估算，未含额外收益' if speed else '标准模式基础收入表，第7轮起为估算。升店价格按当前画面。',
            **({'future_income_estimate_speed': forecast,
                'future_income_default_mode': [income.get(str(i)) for i in upcoming]} if speed else {})}


def compare_economy(view, strategy=None, horizon=3, options=None, facts=None):
    """Compare first decisions and future budgets under an explicit no-more-spending assumption."""
    if type(horizon) is not int or not 1 <= horizon <= 3:
        raise ValueError('horizon_1_to_3')
    facts = facts or opportunities(view, strategy)
    simulation = Simulation.from_state(view)
    funds = view.get('funds')
    result = dict(state_rev=view.get('state_rev'), round=view['round'], scenarios=[],
                  assumption='表中仅执行首个方案，后续假设不再支出。收入按基础表估算，刷新后商品未知。出售需核验实际返还。')
    if funds is None:
        return dict(result,status='funds_unknown')
    if options is None:
        options = [dict(op='hold'),dict(op='upgrade'),dict(op='refresh',count=1),dict(op='refresh',count=2)]
        options.extend(dict(op='buy',slot=c['slot']) for c in view['shop'] if c.get('name'))
        options.extend(dict(op='sell_upgrade',unit=s['unit']) for s in facts['sale_options'])
    if not isinstance(options,list) or len(options)>32:
        raise ValueError('expected_up_to_32_scenarios')
    for option in options:
        op = option.get('op') if isinstance(option,dict) else None
        row = dict(option=option)
        cost = None
        if op=='hold':
            cost = 0
        elif op in ('upgrade','sell_upgrade') and facts['upgrade']['next_level']:
            cost = None if view.get('free_recruit') else view.get('upgrade_cost')
            row['next_level'] = facts['upgrade']['next_level']
            if op=='sell_upgrade':
                sale = next((s for s in facts['sale_options'] if s['unit']==option.get('unit')),None)
                row['sale'] = sale
                if not sale or sale['elite'] or sale['estimated_balance'] is None or cost is None:
                    cost = None
                else:
                    cost -= sale['estimated_balance']-funds
        elif op=='refresh' and facts['refresh_option']:
            count = option.get('count',1)
            if type(count) is int and 1<=count<=10 and (count==1 or not facts['free_refresh']):
                cost = 0 if facts['free_refresh'] else count*view['refresh_cost']
                row['draw_probability'] = None
                row['lost_offers'] = facts['refresh_loses']
        elif op=='buy':
            card = next((c for c in view['shop'] if c['slot']==option.get('slot') and c.get('name')),None)
            if card:
                cost = card.get('cost')
                row['name'] = card['name']
                row['triple'] = any(t['slots']==[card['slot']] for t in facts['triple_options'])
        if cost is None:
            row['status'] = 'unavailable_or_unknown'
        elif cost>funds:
            row.update(status='shortfall', gap=cost-funds)
        else:
            balance = funds-cost
            row['expires_if_ready'] = balance if facts['expires_on_ready'] else 0
            row['carried_with_interest'] = 0 if facts['expires_on_ready'] else balance+int(balance>=5)
            row.update(status='estimated', net_cost=cost, balance=balance, next_budgets=[])
            for income in facts['future_income'][:horizon-1]:
                if income is None:
                    break
                carry = balance+int(balance>=5) if not facts['expires_on_ready'] else 0
                balance = income+carry
                row['next_budgets'].append(balance)
        result['scenarios'].append(row)
    return dict(result,status='estimated')


def sync_slots(entries, reserves):
    # Exclude hallucinated names and ambiguous duplicate assignments.
    counts = Counter(row['unit'] for row in entries if row['unit'])
    return {row['slot']: row['unit'] for row in entries if row['unit']
            and counts[row['unit']] <= reserves.get(row['unit'], 0)}
