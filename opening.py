"""Recognize and operate the timed single-player setup for Speed Simulation."""
from recognition import crop, template_matches

FIXED = {
    'begin': ('difficulty', (1728, 985)),
    'select_pool_left': ('intel', (281, 389)),
    'select_pool_right': ('intel', (922, 389)),
    'confirm_intel': ('intel', (1684, 986)),
    'confirm_strategy': ('strategy_selected', (1670, 991)),
    'confirm_roster': ('roster', (1670, 985)),
}
def opening_phase(frame, templates):
    def matches(key, threshold=.89):
        return key in templates and template_matches(frame, key, templates[key], threshold)

    if matches('opening_difficulty') and matches('opening_speed'):
        return 'difficulty'
    if matches('opening_intel'):
        return 'intel'
    if matches('opening_strategy'):
        return 'strategy_selected' if matches('opening_strategy_detail', .82) else 'strategy'
    if matches('opening_roster'):
        return 'roster'
    return None


def opening_point(phase, action, slot):
    if action in FIXED and FIXED[action][0] == phase and slot is None:
        return FIXED[action][1]
    if type(slot) is not int or not 1 <= slot <= 12:
        raise ValueError('opening_slot_required')
    if action == 'select_strategy' and phase in ('strategy', 'strategy_selected'):
        row, col = divmod(slot-1, 4)
        start_x = 682 if phase == 'strategy_selected' else 1074
        return (start_x+209*col, 370+210*row)
    if action == 'toggle_roster' and phase == 'roster':
        row, col = divmod(slot-1, 6)
        return (718+197*col, 276+389*row)
    raise ValueError('opening_action_unavailable')


def observe_opening(frame, observer):
    phase = opening_phase(frame, observer.templates)
    result = {'phase': phase, 'available_actions': [key for key, value in FIXED.items() if value[0] == phase]}
    if phase == 'intel':
        result['boss_text'] = observer.read(crop(frame, (1546, 548, 1852, 602)))
        result['special_enemies'] = observer.read(crop(frame, (1536, 676, 1863, 802)), detect=True)
    if phase in ('strategy', 'strategy_selected'):
        result['available_actions'].append('select_strategy')
    if phase == 'strategy_selected':
        result['strategy_text'] = observer.read(crop(frame, (1478, 550, 1848, 602)))
    if phase == 'roster':
        result['available_actions'].append('toggle_roster')
        result['selected_v'] = observer.read(crop(frame, (1793, 328, 1907, 369)))
        result['selected_vi'] = observer.read(crop(frame, (1793, 713, 1907, 756)))
    return result
