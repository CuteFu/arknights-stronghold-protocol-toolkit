"""Interactive runner for a single live calibration match."""
import json
import sys
import time
from datetime import datetime
from pathlib import Path

import cv2

from server import (record_plan, record_reflection, placement_options, compare_lineup, configure_simulation, get_round_routes, scan_state, scan_items, resume, suspend, finish, restart, past_matches, scan_board,
                    scan_bench, inspect_operator, inspect_enemy, inspect)
from battle import Action
from defense import Placement
from recognition import adjusted
from server import (apply, battle, end_input_session, input_session, observe, opening, prepare_round,
                    round_ledger, scout_wave, select_strategy, start_input_session, strategy_catalog)

LOG = Path(__file__).parent / '.local' / 'pilot-timing.jsonl'


def execute(cmd):
    op = cmd.pop('command')
    if op in ('start', 'manual_offer', 'manual_accept'):
        return start_input_session()
    if op == 'end':
        return end_input_session()
    readers = {'record_plan': record_plan, 'record_reflection': record_reflection, 'placement_options': placement_options, 'compare_lineup': compare_lineup, 'configure_simulation': configure_simulation, 'get_round_routes': get_round_routes, 'scan_state': scan_state, 'scan_items': scan_items, 'suspend': suspend, 'resume': resume,
               'finish': finish, 'restart': restart, 'past_matches': past_matches, 'inspect': inspect,
               'scan_board': scan_board, 'scan_bench': scan_bench, 'inspect_operator': inspect_operator,
               'inspect_enemy': inspect_enemy}
    if op in readers:
        return readers[op](**cmd)
    if op == 'state':
        return observe()
    if op == 'scout':
        return scout_wave()
    if op == 'strategy_catalog':
        return strategy_catalog()
    if op == 'select_strategy':
        return select_strategy(**cmd)
    if op == 'opening':
        return opening(**cmd)
    if op == 'prepare':
        placements = cmd.get('placements')
        return prepare_round(cmd.get('boss_id'), None if placements is None else [
            Placement(**entry) for entry in placements])
    if op == 'ledger':
        return round_ledger(cmd.get('round'))
    if op == 'actions':
        return apply(cmd['id'], cmd['rev'], [Action(**action) for action in cmd['actions']])
    if op == 'frame':
        frame = adjusted(battle().window.capture())
        path = Path(__file__).parent / '.local' / 'pilot-frame.png'
        path.parent.mkdir(exist_ok=True)
        if cmd.get('small'):
            frame = cv2.resize(frame, (960, 540), interpolation=cv2.INTER_AREA)
        cv2.imwrite(str(path), frame)
        return {'frame': str(path)}
    if op in ('click', 'drag'):
        frame = battle().window.capture()
        h, w = frame.shape[:2]
        return input_session.request({'op': op, 'size': [w, h], **cmd})
    if op == 'wait_round':
        boss_round = battle().simulation.is_leader(cmd['after'])
        timeout = float(cmd.get('timeout', 180 if boss_round else 65))
        deadline = time.monotonic() + min(timeout, 180 if boss_round else 100)
        same_rest_since = None
        while True:
            state = observe()
            if state['phase'] == 'settlement':
                return {**state, 'wait_status': 'settled'}
            if state['phase'] == 'rest' and (state['round'] or 0) > cmd['after']:
                return state
            if state['phase'] in ('ready_confirmation', 'purchase_confirmation', 'deployment_preview'):
                return {**state, 'wait_status': 'requires_action'}
            now = time.monotonic()
            if (state['phase'] == 'rest' and state['round'] == cmd['after'] and state['shop_open']
                    and state['funds'] is not None and state['remaining'] is not None):
                same_rest_since = same_rest_since or now
                if now - same_rest_since >= 2:
                    return {**state, 'wait_status': 'still_in_rest'}
            else:
                same_rest_since = None
            if now >= deadline:
                return {**state, 'wait_status': 'timed_out'}
            time.sleep(.5)
    raise ValueError('unknown_pilot_command')


if __name__ == '__main__':
    session = datetime.now().astimezone().isoformat()
    print(f'pilot ready {session}', flush=True)
    for line in sys.stdin:
        if line.strip() == 'quit':
            break
        start = time.perf_counter()
        at = datetime.now().astimezone().isoformat()
        cmd = {}
        try:
            cmd = json.loads(line)
            result = execute(cmd.copy())
        except Exception as error:
            result = {'error': str(error)}
        duration = round((time.perf_counter() - start) * 1000)
        row = {'session': session, 'at': at, 'duration_ms': duration, 'command': cmd, 'result': result}
        LOG.parent.mkdir(exist_ok=True)
        with LOG.open('a', encoding='utf-8') as output:
            print(json.dumps(row, ensure_ascii=False), file=output)
        print(json.dumps({'duration_ms': duration, **result}, ensure_ascii=False), flush=True)
