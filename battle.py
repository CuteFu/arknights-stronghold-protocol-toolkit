import json
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Literal

import cv2
import win32process
from pydantic import BaseModel, Field

from defense import Placement, estimate_coverage
from input_session import BUTTONS, target_for
from deployment import TILES, bench_point, has_preview
from opening import observe_opening, opening_phase, opening_point
from recognition import Observer, adjusted, crop
from round_ledger import RoundLedger
from routes import assistant_data, boss_details, enemies_from_lines
from window import GameWindow

ROOT = Path(__file__).resolve().parent


class Action(BaseModel):
    op: str
    slot: int | None = Field(None, ge=1, le=6)
    expected_unit: str | None = None
    expected_displaced_unit: str | None = None
    max_cost: int | None = Field(None, ge=0)
    bench_slot: int | None = Field(None, ge=1, le=10)
    tile: str | None = None
    facing: Literal['north', 'east', 'south', 'west'] | None = None
    override_reason: str | None = Field(None, max_length=300)


class Battle:
    def __init__(self, window=None, observer=None, journal=None, input_session=None):
        self.window = window or GameWindow()
        self.input_session = input_session
        self.observer = observer or Observer()
        self.guard = threading.RLock()
        self.cancel = threading.Event()
        self.last_key = None
        self.rev = 0
        self.requests = {}
        self.journal = journal or ROOT / '.local' / 'actions.jsonl'
        self.ledger = None
        self.last_battle_sample = 0.0
        self.reviewed_board = None
        self.opening_intel = None
        self.catalog = json.loads((ROOT / 'assets' / 'current.json').read_text(encoding='utf-8'))
        self.previous_ids = set()
        if self.journal.exists():
            with self.journal.open(encoding='utf-8') as stream:
                for line in stream:
                    try:
                        self.previous_ids.add(json.loads(line)['request_id'])
                    except (ValueError, KeyError):
                        continue

    def sample(self):
        start = time.perf_counter()
        frame = self.window.capture()
        state = self.observer.observe(frame)
        if state['phase'] == 'rest' and not state['shop_open'] and any(
                has_preview(adjusted(frame), tile) for tile in TILES):
            state['phase'] = 'deployment_preview'
        hwnd = self.window.hwnd
        identity = [hwnd, win32process.GetWindowThreadProcessId(hwnd)[1]]
        if self.ledger is None or self.ledger.window_identity != identity:
            self.ledger = RoundLedger(self.journal.with_name('round-ledger.jsonl'), identity)
            self.reviewed_board = None
            self.last_battle_sample = 0.0
        self.ledger.observe(state)
        if self.opening_intel and state['round'] == 1 and state['phase'] == 'rest':
            intel = self.opening_intel
            self.opening_intel = None
            if intel['hwnd'] == hwnd:
                self.ledger.record('opening_intel', **intel)
                if intel['boss']:
                    self.ledger.record('boss_context', boss=intel['boss'], source='opening_intel')
        if state['map_id'] is None and state['phase'] == 'rest' and state['round'] is not None:
            prior = next((event['map_id'] for event in reversed(self.ledger.events) if event.get('map_id')), None)
            if prior is not None:
                state.update(map_id=prior, map_source='earlier_round')
        now = time.monotonic()
        if state['phase'] == 'combat' and self.ledger.current_round == 9 and now - self.last_battle_sample >= 5:
            state['battle_telemetry'] = self.observer.combat_telemetry(frame)
            self.ledger.record('battle_sample', round=9, health=state['health'], **state['battle_telemetry'])
            self.last_battle_sample = now
        stable = {k: v for k, v in state.items() if k not in ('recognition_ms', 'battle_telemetry')}
        stable['window'] = getattr(self.window, 'hwnd', None)
        key = json.dumps(stable, sort_keys=True)
        if self.last_key != key:
            self.rev += 1
            self.last_key = key
        state['state_rev'] = self.rev
        state['elapsed_ms'] = round((time.perf_counter() - start) * 1000)
        if state['phase'] == 'rest':
            state['available_actions'] = ['open_shop'] if not state['shop_open'] else [
                'close_shop', 'buy', 'refresh', 'upgrade']
            if state['shop_open'] and state['remaining'] is not None and state['round'] is not None:
                state['available_actions'].append('ready')
                if state['map_id'] == 'desert-01' and self.input_session is not None:
                    if state['remaining'] > 0:
                        state['available_actions'].append('deploy')
                    if self.ledger.board()['placements']:
                        state['available_actions'].append('swap')
        elif state['phase'] == 'ready_confirmation':
            state['available_actions'] = ['confirm_ready']
        elif state['phase'] == 'purchase_confirmation':
            state['available_actions'] = ['confirm_purchase']
        else:
            state['available_actions'] = []
        state['board'] = self.ledger.board()
        return state, frame

    def observe(self):
        with self.guard:
            return self.sample()[0]

    def opening(self, action=None, phase=None, slot=None, request_id=None):
        with self.guard:
            frame = adjusted(self.window.capture())
            current = opening_phase(frame, self.observer.templates)
            if not action:
                result = observe_opening(frame, self.observer)
                if current == 'intel':
                    self.remember_opening_intel(result)
                return result
            if current is None or current != phase:
                return {'status': 'opening_phase_changed', 'phase': current}
            if not request_id or request_id in self.previous_ids or request_id in self.requests:
                return {'status': 'opening_request_id_required_or_used'}
            if self.input_session is None:
                return {'status': 'input_session_required'}
            opening_point(current, action, slot)
            if action == 'confirm_intel':
                self.remember_opening_intel(observe_opening(frame, self.observer))
            self.previous_ids.add(request_id)
            self.write_event({'event': 'opening_input', 'request_id': request_id,
                              'phase': phase, 'action': action, 'slot': slot})
            self.input_session.request({'op': 'opening', 'phase': phase, 'action': action, 'slot': slot})
            deadline = time.monotonic() + 3
            expected_transition = action.startswith('confirm_') or action == 'begin'
            while True:
                time.sleep(.2)
                frame = adjusted(self.window.capture())
                observed = opening_phase(frame, self.observer.templates)
                if not expected_transition or observed != current or time.monotonic() >= deadline:
                    break
            result = observe_opening(frame, self.observer)
            result['status'] = 'phase_changed' if observed and observed != current else 'reobserve'
            self.write_event({'event': 'opening_result', 'request_id': request_id, 'result': result})
            return result

    def remember_opening_intel(self, state):
        boss = next((entry for line in state['boss_text'] if (entry := boss_details(line))), None)
        self.opening_intel = {'hwnd': self.window.hwnd, 'boss': boss,
                              'boss_text': state['boss_text'], 'special_enemies': state['special_enemies']}

    def scout_wave(self):
        with self.guard:
            state, frame = self.sample()
            if state['phase'] != 'rest' or state['round'] is None:
                return {'status': 'expected_rest_phase', 'state': state}
            if self.input_session is not None:
                self.input_session.request({'op': 'ping'})
            opened = not self.observer.enemy_panel(adjusted(frame))
            if opened:
                self.click(frame, BUTTONS['enemy_preview'])
                deadline = time.monotonic() + 2
                while True:
                    time.sleep(.12)
                    frame = self.window.capture()
                    if self.observer.enemy_panel(adjusted(frame)):
                        break
                    if time.monotonic() >= deadline:
                        return {'status': 'enemy_panel_not_detected', 'round': state['round']}
            report = self.observer.enemies(frame)
            if opened and report.get('status') == 'observed' and not report.get('lines'):
                time.sleep(.25)
                frame = self.window.capture()
                report = self.observer.enemies(frame)
            if report.get('round') != state['round']:
                return {'status': 'enemy_panel_round_unverified', 'report': report}
            report['enemies'], report['boss'] = enemies_from_lines(report['lines'])
            if report['panel_kind'] == 'leader':
                report['enemies'] = []
            report['status'] = 'observed' if report['enemies'] or report['boss'] else 'enemy_names_unresolved'
            if report['boss'] and state['round'] == 9:
                self.ledger.record('boss_context', boss=report['boss'], source='enemy_preview')
            if opened:
                try:
                    self.click(frame, BUTTONS['enemy_preview'])
                    deadline = time.monotonic() + 1.5
                    while True:
                        time.sleep(.15)
                        report['panel_closed'] = not self.observer.enemy_panel(adjusted(self.window.capture()))
                        if report['panel_closed'] or time.monotonic() >= deadline:
                            break
                except (RuntimeError, OSError) as error:
                    report.update(panel_closed=None, close_error=str(error))
            self.ledger.record('wave_scout', round=state['round'], report=report)
            return report

    def prepare_round(self, boss_id=None, placements=None):
        with self.guard:
            state, _ = self.sample()
            if state['phase'] != 'rest' or state['round'] is None:
                return {'status': 'expected_rest_phase', 'state': state}
            if boss_id:
                boss = boss_details(boss_id)
                if boss is None:
                    return {'status': 'unknown_boss', 'boss_id': boss_id}
                self.ledger.record('boss_context', boss=boss, source='provided_from_game')
            if placements is not None:
                tiles = {tile['id']: tile for tile in self.catalog['map']['tiles']}
                cells = [p.grid or tiles.get(p.tile, {}).get('grid') for p in placements]
                if any(cell is None for cell in cells):
                    return {'status': 'placement_grid_required'}
                if len({p.tile for p in placements}) != len(placements) or len({tuple(c) for c in cells}) != len(cells):
                    return {'status': 'duplicate_placement'}
                self.reviewed_board = (self.ledger.run, state['state_rev'], placements)
                self.ledger.record('board_review', round=state['round'],
                                   placements=[placement.model_dump(mode='json') for placement in placements])
            return self.preflight(state)

    def preflight(self, state):
        number = state['round']
        scout = self.ledger.latest('wave_scout', number)
        boss_context = self.ledger.latest('boss_context')
        boss = boss_context['boss'] if boss_context else None
        prior_map = next((event['map_id'] for event in reversed(self.ledger.events)
                          if event.get('map_id')), None)
        map_id = state['map_id'] or prior_map
        board_reviewed = self.reviewed_board is not None and self.reviewed_board[:2] == (self.ledger.run, state['state_rev'])
        board = self.reviewed_board[2] if board_reviewed else [
            Placement(**entry) for entry in state['board']['placements']]
        candidates = set(state['board']['tracked_reserves'])
        funds = state.get('funds')
        candidates.update(card['name'] for card in state['shop'] if card['name'] and
                          funds is not None and card['cost'] is not None and card['cost'] <= funds)
        coverage = estimate_coverage(self.catalog, map_id, number, boss['id'] if boss and number == 9 else None,
                                     board, candidates)
        alerts = []
        if not scout or scout['report']['status'] != 'observed':
            alerts.append('wave_intel_unverified')
        elif any(e['motion'] == 'FLY' for e in scout['report']['enemies']) and not any(
                variant['air_paths'] for variant in coverage.get('variants', [])):
            alerts.append('scouted_air_missing_from_catalog_paths')
        if not board_reviewed:
            alerts.append('board_from_action_history')
        if funds is not None and funds > 0 and (state.get('remaining') or 0) > 0:
            alerts.append('unspent_funds_with_open_slots')
        variants = coverage.get('variants', [])
        if any(any(path['covered_cells'] == 0 for path in variant['air_paths']) for variant in variants):
            alerts.append('uncovered_air_route')
        if any(any(not path['blockers'] for path in variant['ground_paths']) for variant in variants):
            alerts.append('ground_route_without_identified_blocker')
        if any(variant['boss_route_or_hitbox_known'] and not variant['boss_targets'] for variant in variants):
            alerts.append('no_estimated_boss_coverage')
        if number == 9 and variants and any(not variant['boss_route_or_hitbox_known'] for variant in variants):
            alerts.append('boss_geometry_unverified')
        needs_review = number == 9 and (not boss or not board_reviewed or coverage['status'] != 'estimated'
                                       or 'no_estimated_boss_coverage' in alerts
                                       or 'boss_geometry_unverified' in alerts
                                       or 'uncovered_air_route' in alerts
                                       or 'scouted_air_missing_from_catalog_paths' in alerts)
        report_status = 'needs_review' if needs_review else 'estimated' if coverage['status'] == 'estimated' else 'partial'
        return {'status': report_status,
                'round': number, 'map_id': map_id, 'boss': boss, 'funds': funds,
                'remaining': state.get('remaining'), 'board_reviewed': board_reviewed,
                'alerts': alerts, 'coverage': coverage}

    def record_action(self, request_id, action, before, after, verified):
        funds_before = before['funds']
        funds_after = after['funds'] if before['round'] == after['round'] else None
        spend = None
        if action.op in ('buy', 'confirm_purchase', 'refresh', 'upgrade'):
            if funds_before is not None and funds_after is not None and funds_before >= funds_after:
                debit = funds_before - funds_after
                spend = debit if debit or verified else None
        unit = action.expected_unit
        product_kind = None
        if unit and action.op in ('buy', 'confirm_purchase'):
            try:
                product_kind = 'unit' if unit in assistant_data('operator_profiles')['operators'] else 'unknown'
            except (OSError, ValueError, KeyError):
                product_kind = 'unknown'
            if unit in self.catalog.get('equipment', {}):
                product_kind = 'equipment'
        placement = None
        if action.op in ('deploy', 'swap') and verified:
            placement = {'unit': action.expected_unit, 'tile': action.tile, 'facing': action.facing}
        promoted = (verified and action.op in ('buy', 'confirm_purchase') and not before.get('free_recruit')
                    and after.get('free_recruit') and spend is not None and spend > 0)
        self.ledger.record('action', request_id=request_id, round=before['round'] or self.ledger.current_round,
                           op=action.op, unit=unit, product_kind=product_kind, funds_before=funds_before,
                           funds_after=funds_after, coins_spent=spend, placement=placement, verified=verified,
                           displaced_unit=action.expected_displaced_unit if action.op == 'swap' else None,
                           promoted=bool(promoted))

    @staticmethod
    def point(frame, point):
        h, w = frame.shape[:2]
        x, y = point
        return round(x*w/1920), round(y*h/1080)

    def click(self, frame, point):
        if self.input_session is None:
            self.window.click(self.point(frame, point))
            return
        h, w = frame.shape[:2]
        self.input_session.request({'op': 'click', 'point': point, 'size': [w, h]})

    def open_shop(self):
        if self.input_session is None:
            self.window.press('A')
        else:
            self.input_session.request({'op': 'open_shop'})

    def plan_deploy(self, action, state, frame):
        if not action.bench_slot or not action.expected_unit or not action.facing or action.tile not in TILES:
            raise ValueError('deployment_requires_bench_slot_unit_calibrated_tile_and_facing')
        tile = TILES[action.tile]
        if bool(tile.get('boss_only')) != (state['round'] == 9):
            raise ValueError('deployment_tile_belongs_to_other_camera')
        swapping = action.op == 'swap'
        old = next((p['unit'] for p in state['board']['placements'] if p['tile'] == action.tile), None)
        if swapping:
            if not old or old != action.expected_displaced_unit or old == action.expected_unit:
                raise ValueError('swap_requires_matching_displaced_unit')
        elif old:
            raise ValueError('deployment_tile_already_occupied')
        x, y = tile['point']
        area = (x-30, y-78, x+32, y+17)
        before = crop(adjusted(frame), area)

        def send():
            h, w = frame.shape[:2]
            self.input_session.request({'op': 'drag', 'size': [w, h],
                                        'from': bench_point(action.bench_slot), 'to': tile['drop_point']})
            deadline = time.monotonic() + 1.5
            saw_preview = False
            while time.monotonic() < deadline and not self.cancel.wait(.10):
                preview = self.window.capture()
                normalized = adjusted(preview)
                if not has_preview(normalized, action.tile):
                    continue
                saw_preview = True
                if not self.observer.detail_unit_matches(normalized, action.expected_unit):
                    continue
                if not self.cancel.is_set():
                    ph, pw = preview.shape[:2]
                    self.input_session.request({'op': 'face', 'size': [pw, ph],
                                                'tile': action.tile, 'facing': action.facing})
                    return
            reason = 'deployment_unit_not_verified' if saw_preview else 'deployment_preview_not_verified'
            raise RuntimeError(reason)

        def confirmed(new, image):
            if (new['phase'] != 'rest' or new['round'] != state['round'] or
                    new['remaining'] != state['remaining'] - (0 if swapping else 1)):
                return False
            normalized = adjusted(image)
            diff = cv2.absdiff(before, crop(normalized, area))
            return not has_preview(normalized, action.tile) and bool((diff.max(axis=2) > 48).mean() > .13)

        return send, confirmed

    def plan(self, action, state, frame):
        op = action.op
        if op not in state['available_actions']:
            raise ValueError('action_unavailable')
        if op in ('deploy', 'swap'):
            return self.plan_deploy(action, state, frame)
        if op == 'open_shop':
            return self.open_shop, lambda new, _: new['phase'] == 'rest' and new['shop_open']
        if op == 'close_shop':
            return (lambda: self.click(frame, BUTTONS[op]),
                    lambda new, _: new['phase'] == 'rest' and not new['shop_open'])
        if op == 'ready':
            return (lambda: self.click(frame, BUTTONS[op]),
                    lambda new, _: new['mode'] == 'speed' and (
                        new['phase'] in ('combat', 'ready_confirmation') or
                        new['round'] is not None and state['round'] is not None and new['round'] > state['round']))
        if op == 'confirm_ready':
            if self.input_session is None:
                raise ValueError('input_session_required')
            return (lambda: self.input_session.request({'op': 'confirm_ready'}),
                    lambda new, _: new['mode'] == 'speed' and new['phase'] != 'ready_confirmation')
        if op == 'confirm_purchase':
            card = state['purchase']
            if (action.slot != card['slot'] or not action.expected_unit or
                    action.expected_unit != card['name'] or state['round'] is None):
                raise ValueError('purchase_confirmation_mismatch')
            cost = card['cost']
            target = target_for(action.slot, confirm=True)
        elif op == 'buy':
            if action.slot is None or action.slot > len(state['shop']) or not action.expected_unit:
                raise ValueError('slot_and_expected_unit_required')
            card = state['shop'][action.slot - 1]
            if card['name'] != action.expected_unit:
                raise ValueError('shop_card_mismatch')
            cost = card['cost']
            target = target_for(action.slot)
        else:
            cost = state[op + '_cost']
            target = BUTTONS[op]
            if op == 'upgrade':
                center = state.get('upgrade_center')
                if not center or not state.get('shop_level'):
                    raise ValueError('upgrade_layout_unverified')
                target = (center, 983)
        if (cost is None or state['funds'] is None or action.max_cost is None or
                cost > action.max_cost or cost > state['funds']):
            raise ValueError('cost_unverified_or_exceeds_budget')
        expected_funds = state['funds'] - cost

        def verified(new, image):
            if not new['shop_open'] or new['funds'] != expected_funds:
                return False
            if op in ('buy', 'confirm_purchase'):
                return (new['phase'] == 'rest' and new['round'] == state['round'] and
                        ((len(new['shop']) >= action.slot and new['shop'][action.slot - 1]['name'] is None)
                         or (cost == 0 and state.get('free_recruit') and not new.get('free_recruit'))
                         or (cost > 0 and not state.get('free_recruit') and new.get('free_recruit'))))
            if op == 'refresh':
                return new['shop'] != state['shop']
            old_level = state.get('shop_level')
            return old_level is not None and new.get('shop_level') == old_level + 1

        def send():
            self.click(frame, target)
            if op not in ('buy', 'upgrade'):
                return
            deadline = time.monotonic() + 1.0
            while time.monotonic() < deadline and not self.cancel.wait(.1):
                detail = self.window.capture()
                expected = {'cost': cost, 'funds': state['funds'], 'round': state['round']}
                if op == 'buy':
                    confirmation = self.observer.purchase_confirmation(detail, action.slot)
                    expected['name'] = card['name']
                    confirm_point = target_for(action.slot, confirm=True)
                else:
                    confirmation = self.observer.upgrade_confirmation(detail, target[0])
                    confirm_point = target
                if confirmation == expected and not self.cancel.is_set():
                    self.click(detail, confirm_point)
                    return
            raise RuntimeError('confirmation_not_verified')

        return send, verified

    def apply(self, request_id, state_rev, actions):
        if not 1 <= len(actions) <= 12 or not request_id:
            raise ValueError('invalid_batch')
        if len(actions) != 1 and any(a.op in ('ready', 'confirm_ready') for a in actions):
            raise ValueError('ready_requires_own_batch')
        signature = (state_rev, [a.model_dump() for a in actions])
        with self.guard:
            if request_id in self.requests:
                old_signature, result = self.requests[request_id]
                if old_signature != signature:
                    raise ValueError('request_id_reused')
                return result
            if request_id in self.previous_ids:
                return {'status': 'request_seen_in_previous_process', 'state': self.observe(), 'completed': []}
            self.cancel.clear()
            state, frame = self.sample()
            if state['state_rev'] != state_rev:
                return {'status': 'stale_state', 'state': state, 'completed': []}
            if self.input_session is not None:
                try:
                    self.input_session.request({'op': 'ping'})
                except RuntimeError as error:
                    return {'status': str(error), 'state': state, 'completed': []}
            records = []
            preflight = None
            status = 'ok'
            batch_started = time.perf_counter()
            # Journal intent first; after any ambiguous input, rescan rather than replay.
            self.write_event({'request_id': request_id, 'event': 'begin', 'actions': signature[1]})
            for i, action in enumerate(actions):
                try:
                    send, confirmed = self.plan(action, state, frame)
                    self.window.check_foreground()
                except (ValueError, RuntimeError) as error:
                    status = str(error)
                    break
                if self.cancel.is_set():
                    status = 'stopped'
                    break
                if action.op == 'ready':
                    preflight = self.preflight(state)
                    reason = (action.override_reason or '').strip() or None
                    allowed = preflight['status'] != 'needs_review' or bool(reason)
                    self.ledger.record('preflight', round=state['round'], report=preflight,
                                       override_reason=reason, allowed=allowed)
                    if not allowed:
                        status = 'preflight_needs_review'
                        break
                if action.op == 'confirm_ready' and self.ledger.current_round == 9:
                    prior = self.ledger.latest('preflight', 9)
                    if not prior or not prior.get('allowed'):
                        reason = (action.override_reason or '').strip() or None
                        if not reason:
                            status = 'preflight_needs_review'
                            break
                        self.ledger.record('preflight', round=9,
                                           report={'status': 'manually_reviewed_confirmation'},
                                           override_reason=reason, allowed=True)
                before_action = state
                verified_action = False
                try:
                    action_started = time.perf_counter()
                    send()
                    deadline = time.monotonic() + (3 if action.op == 'ready' else 1.5)
                    while not self.cancel.is_set():
                        self.cancel.wait(.10)
                        state, frame = self.sample()
                        if confirmed(state, frame):
                            verified_action = True
                            records.append({'index': i, 'op': action.op,
                                            'duration_ms': round((time.perf_counter() - action_started) * 1000)})
                            if action.op in ('deploy', 'swap'):
                                records[-1].update(unit=action.expected_unit, tile=action.tile,
                                                   facing=action.facing, facing_source='input_gesture')
                            break
                        if time.monotonic() >= deadline:
                            status = 'effect_unconfirmed'
                            break
                    if self.cancel.is_set():
                        status = 'stopped_reobserve'
                except Exception as error:
                    status = 'effect_unconfirmed'
                    try:
                        state, frame = self.sample()
                    except (RuntimeError, OSError):
                        pass
                    self.write_event({'request_id': request_id, 'event': 'input_error', 'error': str(error)})
                self.record_action(request_id, action, before_action, state, verified_action)
                state['board'] = self.ledger.board()
                if status != 'ok':
                    break
            result = {'status': status, 'completed': records, 'state': state,
                      'duration_ms': round((time.perf_counter() - batch_started) * 1000)}
            if preflight is not None:
                result['preflight'] = preflight
            self.requests[request_id] = (signature, result)
            self.write_event({'request_id': request_id, 'event': 'result', **result})
            return result

    def write_event(self, record):
        self.journal.parent.mkdir(parents=True, exist_ok=True)
        with self.journal.open('a', encoding='utf-8') as stream:
            print(json.dumps({'at': datetime.now().astimezone().isoformat(), **record}, ensure_ascii=False), file=stream)

    def wait_for_change(self, state_rev, timeout):
        deadline = time.monotonic() + min(max(timeout, 0), 25)
        while True:
            state = self.observe()
            if state['state_rev'] != state_rev or time.monotonic() >= deadline:
                return state
            time.sleep(.25)
