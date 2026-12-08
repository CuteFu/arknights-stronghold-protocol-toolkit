"""Transitions for single-player simulations."""
import time
import cv2

from recognition import ROOT, adjusted, crop, template_matches, rest_theme
from opening import opening_phase

SCREENS = {'suspend': ((550, 448, 1370, 515), (1440, 723), 'suspend_confirm'),
           'resume': ((1695, 983, 1865, 1031), (1765, 1005), 'reconnect'),
           'finish': ((1520, 952, 1818, 1024), (1672, 984), 'settlement_return'),
           'restart': ((1135, 937, 1440, 1038), (1265, 978), 'speed_home')}


def matches_screen(frame, action, templates):
    area, _, anchor = SCREENS[action]
    icon = cv2.imread(str(ROOT / 'assets' / (anchor+'.png')))
    if cv2.matchTemplate(crop(frame, area), icon, cv2.TM_CCOEFF_NORMED).max() < .84:
        return False
    if action == 'finish':
        return any(template_matches(frame, k, templates[k], .88)
                   for k in ('settlement_completed', 'settlement_interrupted'))
    return True


def lifecycle_input(window, frame, templates, action, observer):
    if action in SCREENS and matches_screen(frame, action, templates):
        x, y = SCREENS[action][1]
        if action == 'restart' and observer.simulation.mode == 'standard':
            icon = cv2.imread(str(ROOT / 'assets/standard_home.png'))
            mark = cv2.imread(str(ROOT / 'assets/standard_home_icon.png'))
            if (cv2.matchTemplate(frame[940:1045, 1540:1885], icon, cv2.TM_CCOEFF_NORMED).max() < .86
                    and cv2.matchTemplate(frame[915:1050, 1470:1630], mark, cv2.TM_CCOEFF_NORMED).max() < .91):
                raise RuntimeError('standard_home_unverified')
            x, y = 1710, 985
        h, w = window.capture().shape[:2]
        window.click((round(x*w/1920), round(y*h/1080)))
    elif action == 'menu' and observer.mode_matches(frame) and rest_theme(frame, templates):
        h, w = window.capture().shape[:2]
        window.click((round(81*w/1920), round(75*h/1080)))
    else:
        raise RuntimeError('unexpected_simulation_screen')


def transition(current, action, request_id):
    with current.guard:
        if not request_id or request_id in current.previous_ids or request_id in current.requests:
            return {'status': 'request_id_required_or_used'}
        if action not in SCREENS:
            raise ValueError('unknown_transition')
        if action == 'suspend':
            state = current.observe()
            if state['phase'] != 'rest' or not state['shop_open']:
                return {'status': 'expected_rest_phase'}
            current.ledger.record('checkpoint', round=state['round'], funds=state['funds'],
                                  remaining=state['remaining'], health=state['health'])
            current.input_session.request({'op': 'lifecycle', 'action': 'menu'})
            time.sleep(.65)
        frame = adjusted(current.window.capture())
        if action == 'finish':
            # The round counter appears before the return button fades in.
            deadline = time.monotonic()+4
            while not matches_screen(frame, action, current.observer.templates) and time.monotonic() < deadline:
                time.sleep(.2)
                frame = adjusted(current.window.capture())
        if not matches_screen(frame, action, current.observer.templates):
            return {'status': 'unexpected_simulation_screen'}
        if action == 'finish' and current.ledger and current.ledger.current_round:
            current.sample()
        current.previous_ids.add(request_id)
        current.write_event({'event': 'transition', 'action': action, 'request_id': request_id})
        current.input_session.request({'op': 'lifecycle', 'action': action})
        end = time.monotonic()+25
        opened = False
        retried = False
        while time.monotonic() < end:
            time.sleep(.25)
            try:
                frame = adjusted(current.window.capture())
            except RuntimeError as error:
                if str(error) == 'capture_empty':
                    continue
                raise
            if action == 'suspend' and matches_screen(frame, 'resume', current.observer.templates):
                return {'status': 'ok', 'phase': 'suspended'}
            if action == 'resume' and rest_theme(frame, current.observer.templates):
                state = current.observe()
                if state['phase'] != 'rest':
                    continue
                if not state['shop_open']:
                    if not opened:
                        current.open_shop()
                        opened = True
                    continue
                checkpoint = current.ledger.latest('checkpoint')
                if checkpoint and any(state[k] != checkpoint[k] for k in ('round','funds','remaining','health')):
                    return {'status': 'checkpoint_mismatch', 'state': state}
                return {'status': 'ok', 'phase': 'rest', 'state': state,
                        'checkpoint_verified': bool(checkpoint),
                        'bench': current.scan('bench', True), 'board': current.scan('board', True)}
            if (action == 'finish' and not retried and time.monotonic() >= end-17
                    and matches_screen(frame, 'finish', current.observer.templates)):
                current.input_session.request({'op':'lifecycle', 'action':'finish'})
                retried = True
            if action == 'finish' and matches_screen(frame, 'restart', current.observer.templates):
                # The button becomes visible before the home animation accepts input.
                time.sleep(1.1)
                return {'status': 'ok', 'phase': 'home'}
            if action == 'restart':
                if opening_phase(frame, current.observer.templates) == 'difficulty':
                    return {'status': 'ok', 'phase': 'difficulty'}
                if (not retried and time.monotonic() >= end-22 and
                        matches_screen(frame, 'restart', current.observer.templates)):
                    current.input_session.request({'op': 'lifecycle', 'action': action})
                    retried = True
        return {'status': 'transition_unverified'}
