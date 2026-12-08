"""Recognize and operate the timed single-player setup for personal simulations."""
import re
import time

from recognition import adjusted, crop, template_matches
from simulation import SPEED
from strategy import availability, catalog, confirm_enabled, detail, read_pools, scroll_thumb


FIXED = {
    'begin': ('difficulty', (1728, 985)),
    'select_pool_left': ('intel', (281, 389)),
    'select_pool_right': ('intel', (922, 389)),
    'confirm_intel': ('intel', (1684, 986)),
    'confirm_strategy': ('strategy_selected', (1670, 991)),
    'confirm_roster': ('roster', (1670, 985)),
}


def opening_phase(frame, templates, observer=None):
    def matches(key, threshold=.89):
        return key in templates and template_matches(frame, key, templates[key], threshold)

    if matches('opening_difficulty'):
        return 'difficulty'
    def checked(phase):
        if observer is None:
            return phase
        if getattr(observer, 'simulation', SPEED) != SPEED:
            return phase if observer.mode_matches(frame) else 'mode_mismatch'
        label = ''.join(''.join(observer.read(frame[24:71, 151:358])).split())
        return 'mode_mismatch' if re.fullmatch(r'规程等级[0-9]+', label) else phase

    if matches('opening_intel'):
        return checked('intel')
    standard = observer is not None and getattr(observer, 'simulation', SPEED) != SPEED
    if matches('opening_strategy') or (standard and '选择策略' in ''.join(observer.read(frame[16:90, 815:1130]))):
        # Locked previews can replace the confirmation button. The list
        # still slides to the left when their detail panel is open.
        if matches('opening_strategy_detail', .82) or (scroll_thumb(frame, True) and not scroll_thumb(frame, False)):
            return checked('strategy_selected')
        return checked('strategy')
    if matches('opening_roster'):
        return checked('roster')
    if observer is not None and getattr(observer, 'simulation', SPEED) != SPEED:
        header = ''.join(observer.read(frame[15:91, 550:884]))
        if '确认本局信息' in header or '确认本局信息' in ''.join(observer.read(frame[15:91, 606:983])):
            return checked('intel')
        if any('确定自选编队' in ''.join(observer.read(frame[19:88, x:y])) for x, y in ((805, 1170), (720, 1090))):
            return checked('roster')
    return None


def compact_roster(frame, observer):
    return getattr(observer, 'simulation', SPEED) != SPEED and not observer.matches(frame, 'opening_roster', .89) and '确定自选编队' in ''.join(observer.read(frame[19:88, 720:1090]))


def roster_cards(frame, observer):
    compact = compact_roster(frame, observer)
    cards = []
    for i in range(12):
        row, col = divmod(i, 6)
        if compact:
            x, y = 825+177*col, 394+400*row
            names = observer.read(frame[y-17:y+15, x-66:x+63])
            disabled = observer.read(frame[y+21:y+51, x-66:x+63])
        else:
            x, y = 718+197*col, 422+386*row
            names = observer.read(frame[y-5:y+28, x-57:x+65])
            disabled = observer.read(frame[y+33:y+72, x-66:x+63])
        cards.append({'slot': i+1, 'tier': 'V' if row == 0 else 'VI', 'name': names,
                      'name_readable': any(re.search(r'[一-鿿W]', word) for word in names),
                      'disabled': any('禁用' in word for word in disabled)})
    return cards


def roster_options(cards):
    return {tier: [c['slot'] for c in cards if c['tier'] == tier and not c.get('disabled')
                   and c.get('name_readable', bool(c.get('name')))] for tier in ('V','VI')}


def roster_verified(page, picks):
    for tier, count in [('selected_v',sum(s<=6 for s in picks)),('selected_vi',sum(s>6 for s in picks))]:
        if ''.join(page.get(tier, [])).replace(' ','') != f'{count}/2':
            return False
    return True


def opening_point(phase, action, slot, compact=False):
    if action in FIXED and FIXED[action][0] == phase and slot is None:
        return FIXED[action][1]
    if type(slot) is not int or not 1 <= slot <= 12:
        raise ValueError('opening_slot_required')
    if action == 'toggle_roster' and phase == 'roster':
        row, col = divmod(slot-1, 6)
        if compact:
            return (825+177*col, 260+400*row)
        return (718+197*col, 276+389*row)
    raise ValueError('opening_action_unavailable')


def observe_opening(frame, observer, context=None):
    simulation = getattr(observer, 'simulation', SPEED)
    phase = opening_phase(frame, observer.templates, observer)
    result = {**simulation.info(), 'phase': phase, 'available_actions': [key for key, value in FIXED.items() if value[0] == phase]}
    if phase == 'difficulty':
        selected = difficulty_selected(frame, observer)
        result['available_actions'] = ['begin'] if selected else ['select_difficulty']
        result['selection_verified'] = selected
    if phase == 'intel':
        result['intel'] = read_pools(frame, observer)
        result['boss_text'] = observer.read(crop(frame, (1546, 548, 1852, 602)))
        result['special_enemies'] = observer.read(crop(frame, (1536, 676, 1863, 802)), detect=True)
        if simulation != SPEED and not any(result['boss_text']):
            result['boss_text'] = observer.read(frame[482:545, 1460:1820])
            result['special_enemies'] = observer.read(frame[600:746, 1440:1800], detect=True)
    if phase in ('strategy', 'strategy_selected'):
        result['available_actions'].append('select_strategy')
        result['covenants'] = context or availability({}, None, simulation)
        result['choices'] = catalog(result['covenants'], simulation)
    if phase == 'strategy_selected':
        result['strategy_text'], result['selected_strategy'] = detail(frame, observer, result['choices'])
        result['confirm_enabled'] = confirm_enabled(frame)
        if not result['confirm_enabled'] or not result['selected_strategy']:
            result['available_actions'].remove('confirm_strategy')
    if phase == 'roster':
        result['available_actions'].append('toggle_roster')
        compact = compact_roster(frame, observer)
        result['selected_v'] = observer.read(frame[295:343, 1805:1915] if compact else frame[328:369, 1793:1907])
        result['selected_vi'] = observer.read(frame[695:743, 1805:1915] if compact else frame[713:756, 1793:1907])
    return result


def difficulty_selected(frame, observer):
    # The list can display several levels. Only the footer names the active one.
    label = ''.join(''.join(observer.read(frame[1008:1062, 5:212])).split())
    if re.fullmatch(r'规程等级[0-9]+|极速模拟', label):
        return label == observer.simulation.label
    if observer.simulation == SPEED and observer.matches(frame, 'opening_speed', .89):
        return '当前选择' in ''.join(observer.read(frame[498:545, 1118:1272]))
    return False


def difficulty_rows(frame, observer):
    region = frame[104:903, 1140:1910]
    data = observer.ocr(region, use_det=True, use_cls=False, text_score=.75)
    labels = {}
    for text, box in zip(data.txts or (), data.boxes if data.boxes is not None else ()):
        name = ''.join(text.split())
        if re.fullmatch(r'规程等级(?:[1-9]|1[0-9]|20)|极速模拟', name):
            x, y = box.mean(axis=0)
            labels[name] = (1140 + int(x), 104 + int(y))
    return labels


def select_difficulty(current, request_id):
    observer = current.observer
    current.previous_ids.add(request_id)
    current.write_event(dict(event='select_difficulty', request_id=request_id, **current.simulation.info()))
    previous = None
    for _ in range(40):
        frame = adjusted(current.window.capture())
        if opening_phase(frame, observer.templates) != 'difficulty':
            return {'status': 'opening_phase_changed'}
        if difficulty_selected(frame, observer):
            return {'status': 'selected', 'phase': 'difficulty', **current.simulation.info()}
        rows = difficulty_rows(frame, observer)
        if current.simulation.label in rows:
            current.input_session.request({'op': 'opening', 'phase': 'difficulty', 'action': 'choose_level'})
            for _ in range(6):
                time.sleep(.22)
                frame = adjusted(current.window.capture())
                if opening_phase(frame, observer.templates) == 'difficulty' and difficulty_selected(frame, observer):
                    return {'status': 'selected', 'phase': 'difficulty', **current.simulation.info()}
            return {'status': 'difficulty_locked_or_unverified'}
        if not rows or set(rows) == previous:
            break
        previous = set(rows)
        indices = [int(label[4:]) if label != '极速模拟' else 0 for label in rows]
        if current.simulation == SPEED or '极速模拟' in rows:
            return {'status': 'wrong_difficulty_menu', 'target': current.simulation.label}
        direction = -1 if current.simulation.level < min(indices) else 1
        current.input_session.request({'op': 'opening', 'phase': 'difficulty', 'action': 'scroll_levels',
                                       'value': direction})
        time.sleep(.52)
    return {'status': 'difficulty_not_visible', 'target': current.simulation.label}
