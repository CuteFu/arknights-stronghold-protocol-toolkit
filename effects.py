"""In-game item and strategy targets on the expanded shop screen."""
import re
import time

import cv2

from deployment import map_tiles, usable_tile
from recognition import ROOT, adjusted, crop, SHOP_RECTS
from planning import item_info


def activation(card):
    if not card or not card.get('manual_activation'):
        return None
    text = card['description']
    price = re.search(r'消耗(\d+)', text)
    kind = 'click' if '点击使用' in text else 'shop' if '调度中心内' in text else 'field'
    return {'kind': kind, 'cost': int(price[1]) if price else None,
            'variable': '指令消耗资金' in text, 'once': '每场模拟限1次' in text,
            'limit': 2 if '每回合限2次' in text else None}


def item_point(slot, boss=False):
    if type(slot) != int or not 1 <= slot <= 8:
        raise ValueError('invalid_item_slot')
    return [1252 + (60 if boss else 0) - 117*(slot-1), 576]


def inventory_slots(frame, boss=False):
    badge = cv2.imread(str(ROOT / 'assets/rank-frame.png'), 0)
    result = []
    for slot in range(1, 9):
        x, _ = item_point(slot, boss)
        patch = cv2.cvtColor(frame[455:521, x-78:x-12], cv2.COLOR_BGR2GRAY)
        score = cv2.matchTemplate(patch, badge, cv2.TM_CCOEFF_NORMED).max()
        if score >= .55:
            result.append(slot)
    return result


def strategy_lit(frame):
    ring = frame[283:416, 1778:1912]
    return cv2.countNonZero(cv2.inRange(ring, (100,130,0), (255,255,110))) > 1000


def strategy_source():
    return [1844, 350]


def shop_target(slot):
    x, y, right, bottom = SHOP_RECTS[slot-1]
    return [(x+right)//2, (y+bottom)//2]


def item_detail(current, frame, number, slot):
    if slot not in inventory_slots(adjusted(frame), current.simulation.is_leader(number)):
        raise RuntimeError('item_slot_unverified')
    current.input_session.request({'op': 'item_detail', 'slot': slot, 'boss': current.simulation.is_leader(number)})
    time.sleep(.5)
    panel = adjusted(current.window.capture())
    name = current.observer.detail_unit(panel)
    if name and item_info(name) or not current.observer.shop_expanded(panel):
        current.open_shop()
        deadline = time.monotonic()+1.8
        while time.monotonic() < deadline:
            time.sleep(.18)
            restored = adjusted(current.window.capture())
            if current.observer.shop_expanded(restored) and current.observer.remaining(restored) is not None:
                time.sleep(.2)
                break
        else:
            raise RuntimeError('shop_not_restored')
    if not name or not item_info(name):
        raise RuntimeError('item_identity_unverified')
    return name


def income_confirmed(name, before, after):
    if before.get('funds') is None or after.get('funds') is None or 'item_slots' not in after:
        return False
    if len(before['item_slots']) - len(after['item_slots']) != 1:
        return False
    delta = after['funds'] - before['funds']
    if name == '盟约之币':
        return delta in (1, 2)
    if name == '驮兽储蓄罐':
        return 1 <= delta <= 12
    return name == '定期存折' and delta > 0


def plan_effect(current, action, state, frame):
    number = state['round']
    is_item = action.op == 'use_item'
    card = current.strategy
    rule = {'kind': 'field', 'cost': 0} if is_item else activation(card)
    if not rule or (not is_item and action.effect != card['name']):
        raise ValueError('wrong_strategy')
    # Only a sent gesture can consume an item. A failed identity check leaves
    # other verified targets available to the model.
    prior_effect = next((e for e in reversed(current.ledger.events)
                         if e.get('effect') == action.effect and e.get('round') == number
                         and (e['event'] == 'effect_sent' or e['event'] == 'action' and e.get('verified'))), None)
    if prior_effect and prior_effect['event'] == 'effect_sent':
        raise ValueError('prior_effect_requires_reconciliation')
    if not is_item:
        if not strategy_lit(adjusted(frame)):
            raise ValueError('strategy_not_lit')
        if rule['variable'] or rule['cost'] is None:
            raise ValueError('live_strategy_cost_required')
        if rule['cost'] > min(state['funds'], action.max_cost or 0):
            raise ValueError('strategy_cost_exceeds_budget')
        uses = [e for e in current.ledger.events if e.get('event') == 'effect_sent'
                and e['effect'] == card['name']]
        if rule['once'] and uses or rule['limit'] and sum(e['round'] == number for e in uses) >= rule['limit']:
            raise ValueError('strategy_limit_reached')
    elif not item_info(action.effect) or not action.item_slot or item_info(action.effect)['name'] != action.effect:
        raise ValueError('item_and_slot_required')
    elif action.effect == '人事部文档' and len(state['board']['placements']) + state['remaining'] >= 9:
        raise ValueError('deployment_limit_already_nine')
    elif action.effect == '投机骰子':
        raise ValueError('strategy_choice_panel_uncalibrated')
    elif action.effect == '信标':
        raise ValueError('operator_consumption_unverified')
    message = {'op': action.op, 'kind': rule['kind'], 'boss': current.simulation.is_leader(number), 'slot': action.item_slot}
    if rule['kind'] == 'field':
        tile = map_tiles(state.get('map_id'), number, current.simulation).get(action.tile)
        if not tile or not usable_tile(tile, number, current.simulation) or not action.expected_unit:
            raise ValueError('effect_target_required')
        if not any(p['tile'] == action.tile and p['unit'] == action.expected_unit
                   for p in state['board']['placements']):
            raise ValueError('effect_target_mismatch')
        message['tile'] = action.tile
    elif rule['kind'] == 'shop':
        if not action.slot or action.slot > len(state['shop']) or not action.expected_unit or (
                state['shop'][action.slot-1]['name'] != action.expected_unit):
            raise ValueError('effect_shop_target_mismatch')
        message['slot'] = action.slot
    prior = current.scanner.scan(frame, number, 'bench', True)['entries']

    def send():
        if is_item and item_detail(current, frame, number, action.item_slot) != action.effect:
            raise RuntimeError('wrong_item')
        image = adjusted(current.window.capture())
        if rule['kind'] == 'field':
            entries = current.scanner.scan(image, number, 'board', True)['entries']
            target = next((r for r in entries if r['tile'] == action.tile), None)
            if target is None or target['unit'] not in (None, action.expected_unit):
                raise RuntimeError('effect_target_unverified')
            if not target['unit']:
                current.field_detail(image, number, action.tile, action.expected_unit)
                current.open_shop()
                time.sleep(.65)
                image = adjusted(current.window.capture())
                if not current.observer.shop_expanded(image) or current.observer.remaining(image) != state['remaining']:
                    raise RuntimeError('effect_target_camera_unverified')
                if is_item and action.item_slot not in inventory_slots(image, current.simulation.is_leader(number)):
                    raise RuntimeError('item_slot_changed')
        if current.cancel.is_set():
            return
        current.ledger.record('effect_sent', round=number, effect=action.effect, target=action.expected_unit,
                              tile=action.tile, slot=action.item_slot)
        current.input_session.request(message)
        time.sleep(.55)

    def confirmed(new, image):
        if new['phase'] != 'rest' or new['round'] != number or not new['shop_open']:
            return False
        if is_item:
            if action.effect in ('盟约之币', '驮兽储蓄罐', '定期存折'):
                return income_confirmed(action.effect, state, new)
            if action.effect in ('一次性促销券', '寻呼模块'):
                return new.get('free_recruit') and new['shop'] != state['shop']
            if action.effect == '人事部文档':
                return new['remaining'] == state['remaining'] + 1
            if action.effect == '人事部记录':
                return new['shop'] != state['shop']
            if item_info(action.effect)['consumed'] and action.effect != '博士投影':
                return len(new.get('item_slots', [])) < len(state['item_slots'])
            panel = current.field_detail(image, number, action.tile, action.expected_unit)
            try:
                text = ''.join(current.observer.read(crop(panel, (149, 765, 655, 1030)), detect=True))
                product = item_info(action.effect).get('recipe', {}).get('product')
                return action.effect in text or bool(product and product in text)
            finally:
                current.open_shop()
                time.sleep(.45)
        if action.effect == '幻画为真':
            after = current.scanner.scan(image, number, 'bench', True)['entries']
            return any(r['unit'] == action.expected_unit and prior[r['slot']-1]['occupancy'] == 'empty' for r in after)
        if action.effect == '私募基金':
            return new['funds'] is not None and 1 <= new['funds']-state['funds'] <= 6
        if rule['kind'] == 'shop' or action.effect in ('广交豪杰', '内部货源'):
            return new['shop'] != state['shop'] and new['funds'] == state['funds'] - rule['cost']
        # The icon going inactive verifies use, not a delayed combat result.
        return (not strategy_lit(adjusted(image)) and
                new['funds'] == state['funds'] - rule['cost'])

    return send, confirmed
