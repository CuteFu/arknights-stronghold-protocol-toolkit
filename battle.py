import json
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Literal

import cv2
import win32process
from pydantic import BaseModel, Field

from mechanics import acquisition, actor_profiles, affiliations
from combat_analysis import field_bars, wave_report
from defense import Placement, estimate_coverage, full_board_changes, growth_plan
from input_session import BUTTONS, target_for
from deployment import TILES, map_tiles, bench_point, has_preview, usable_tile
from opening import observe_opening, opening_phase, opening_point, select_difficulty, difficulty_selected
from recognition import Observer, adjusted, crop
from round_ledger import RoundLedger, ordinary_copies
from strategy import StrategyPicker, availability, catalog, lookup
from routes import assistant_data, enemy_pool, boss_details, enemies_from_lines
from window import GameWindow
from scanning import Scanner, retreat_button
from simulation import SPEED
from planning import guidance, opportunities, equipment, item_info
from effects import item_point, activation, plan_effect, inventory_slots, strategy_lit, item_detail

ROOT = Path(__file__).resolve().parent


class Action(BaseModel):
    op: str
    slot: int | None = Field(None, ge=1, le=6)
    expected_unit: str | None = None
    expected_displaced_unit: str | None = None
    max_cost: int | None = Field(None, ge=0)
    bench_slot: int | None = Field(None, ge=1, le=10)
    tile: str | None = None
    destination: str | None = None
    effect: str | None = None
    item_slot: int | None = Field(None, ge=1, le=8)
    facing: Literal['north', 'east', 'south', 'west'] | None = None
    override_reason: str | None = Field(None, max_length=300)


class Battle:
    def __init__(self, window=None, observer=None, journal=None, input_session=None, simulation=SPEED):
        self.simulation = simulation
        self.window = window or GameWindow()
        self.input_session = input_session
        self.observer = observer or Observer(simulation)
        self.guard = threading.RLock()
        self.scanner = Scanner(simulation)
        self.cancel = threading.Event()
        self.last_key = None
        self.rev = 0
        self.requests = {}
        self.journal = journal or ROOT / '.local' / 'actions.jsonl'
        self.ledger = None
        self.last_rest_hud = None
        self.item_cache = {}
        self.last_battle_sample = 0.0
        self.reviewed_board = None
        self.opening_intel = None
        self.strategy = None
        self.pool_side = None
        self.pending_strategy = None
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
        captured = time.perf_counter()
        state = self.observer.observe(frame)
        if state['phase'] == 'rest' and not state['shop_open']:
            normalized = adjusted(frame)
            matches = [name for name, tile in TILES.items()
                       if usable_tile(tile, state['round'], self.simulation) and has_preview(normalized, name)]
            if matches:
                state['phase'] = 'deployment_preview'
                if len(matches) == 1:
                    state['preview_tile'] = matches[0]
                    state['preview_unit'] = self.observer.detail_unit(normalized)
        hwnd = self.window.hwnd
        identity = [hwnd, win32process.GetWindowThreadProcessId(hwnd)[1]]
        if self.ledger is None or self.ledger.window_identity != identity:
            self.ledger = RoundLedger(self.journal.with_name('round-ledger.jsonl'), identity, self.simulation)
            self.reviewed_board = None
            self.last_battle_sample = 0.0
        old_run = self.ledger.run
        if (self.simulation != SPEED and state['phase'] == 'rest' and state.get('round')
                and not self.simulation.is_leader(state['round']) and not state['map_id']):
            from boards import identify_map
            state['map_id'] = identify_map(frame, state['shop_open'])
        if state['phase'] == 'rest' and state.get('round'):
            self.last_rest_hud = (self.ledger.run, state['round'])
        if state['phase'] == 'supply':
            # The round counter may be visible before the deployment count. The ledger
            # only commits a rest when the latter is ready, which can be after the reward.
            state['round'] = (self.last_rest_hud[1] if self.last_rest_hud and self.last_rest_hud[0] == self.ledger.run
                              else self.ledger.current_round)
        if (self.ledger.current_round == 15 and state.get('outcome') == 'completed'
                and state.get('rounds_cleared') != 15):
            state.update(phase='settlement_animation', raw_rounds_cleared=state.pop('rounds_cleared'))
            state.pop('outcome')
        self.ledger.observe(state)
        self.ledger.check_delayed_merge(state)
        if old_run != self.ledger.run:
            self.scanner.cache.clear()
            self.scanner.field_samples.clear()
            self.reviewed_board = None
        if self.opening_intel and state['round'] == 1 and state['phase'] == 'rest':
            intel = self.opening_intel
            self.opening_intel = None
            if intel['hwnd'] == hwnd:
                self.ledger.record('opening_intel', strategy=self.strategy, **intel)
                if intel['boss']:
                    self.ledger.record('boss_context', boss=intel['boss'], source='opening_intel')
        if self.strategy is None and state['phase'] == 'rest':
            self.strategy = (self.ledger.latest('opening_intel') or {}).get('strategy')
        if state['map_id'] is None and state['phase'] == 'rest' and state['round'] is not None:
            prior = next((event['map_id'] for event in reversed(self.ledger.events) if event.get('map_id')), None)
            if prior is not None:
                state.update(map_id=prior, map_source='earlier_round')
        if state.get('map_id') and state['phase'] == 'rest' and not any(
                e.get('map_id') for e in self.ledger.events):
            self.ledger.record('map_identified', map_id=state['map_id'])
        if self.simulation != SPEED and state['phase'] == 'rest':
            self.scanner.map_id = state['map_id']
        now = time.monotonic()
        if state['phase'] == 'combat' and self.ledger.current_round and now - self.last_battle_sample >= 1.5:
            state['battle_telemetry'] = self.observer.combat_telemetry(frame)
            if not self.simulation.is_leader(self.ledger.current_round):
                state['battle_telemetry']['boss_hp_fraction_estimate'] = None
            wave = self.ledger.current_round
            units = self.ledger.board()['placements']
            bars = field_bars(adjusted(frame), units, TILES, self.simulation.is_leader(wave))
            self.ledger.record('battle_sample', round=wave, health=state['health'],
                               bars=bars, units={p['tile']:p['unit'] for p in units},
                               **state['battle_telemetry'])
            self.last_battle_sample = now
        stable = {k: v for k, v in state.items() if k not in ('recognition_ms', 'battle_telemetry', 'map_source')}
        stable['window'] = getattr(self.window, 'hwnd', None)
        key = json.dumps(stable, sort_keys=True)
        if self.last_key != key:
            self.rev += 1
            self.last_key = key
        state['state_rev'] = self.rev
        state['elapsed_ms'] = round((time.perf_counter() - start) * 1000)
        if state['phase'] == 'rest' and hasattr(self.observer, 'calls'):
            self.ledger.record('timing', round=state.get('round'), shop_open=state.get('shop_open'),
                               elapsed_ms=state['elapsed_ms'],
                               capture_ms=round((captured-start)*1000, 2),
                               recognition_ms=state['recognition_ms'], ocr=self.observer.calls.copy())
        if state['phase'] == 'rest':
            state['available_actions'] = ['open_shop'] if not state['shop_open'] else [
                'close_shop', 'buy', 'refresh', 'upgrade']
            if state['shop_open'] and state['remaining'] is not None and state['round'] is not None:
                state['available_actions'].append('ready')
                state['activation'] = activation(self.strategy)
                if self.input_session and state['funds'] is not None:
                    if state['activation'] and state['activation']['once'] and any(
                            e['event'] == 'effect_sent' and e['effect'] == self.strategy['name']
                            for e in self.ledger.events):
                        state['activation'] = None
                    if state['activation'] and strategy_lit(adjusted(frame)):
                        state['available_actions'].append('use_strategy')
                    state['item_slots'] = inventory_slots(adjusted(frame), self.simulation.is_leader(state['round']))
                    if self.ledger.board()['placements'] and state['item_slots']:
                        state['available_actions'].append('use_item')
                if self.input_session and self.ledger.board()['tracked_reserves'] and state.get('funds') is not None:
                    state['available_actions'].append('sell')
                tiles = map_tiles(state['map_id'], state['round'], self.simulation)
                blocked = self.disputed_tiles(state)
                if blocked:
                    state['preview_mismatches'] = blocked
                state['deployment_tiles'] = {k: t['terrain'] for k, t in tiles.items()
                                             if k not in blocked and usable_tile(t, state['round'], self.simulation)}
                if state['deployment_tiles'] and self.input_session is not None:
                    if state['remaining'] > 0:
                        state['available_actions'].append('deploy')
                    if self.ledger.board()['placements']:
                        state['available_actions'].extend(['swap', 'retreat', 'move', 'rotate', 'swap_field'])
        elif state['phase'] == 'equipment_full':
            state['available_actions'] = ['resolve_equipment'] if self.input_session else []
        elif state['phase'] == 'supply':
            state['available_actions'] = ['choose_supply'] if state['round'] and self.input_session else []
        elif state['phase'] == 'ready_confirmation':
            state['available_actions'] = ['confirm_ready']
        elif state['phase'] == 'purchase_confirmation':
            state['available_actions'] = ['confirm_purchase']
        elif state.get('preview_tile'):
            state['available_actions'] = ['cancel_deployment']
        else:
            state['available_actions'] = []
        state['board'] = self.ledger.board()
        if state['board']['pending_merges'] and state['phase'] == 'rest' and state.get('shop_open'):
            self.resolve_merges(state, frame)
        return state, frame

    def resolve_merges(self, state, frame):
        pending = state['board']['pending_merges']
        if not pending:
            return
        scan = self.scanner.scan(frame, state['round'], 'board', True)
        observed = {e['tile']: e for e in scan['entries']}
        for name, tiles in pending.items():
            survivors = [t for t in tiles if observed.get(t, {}).get('unit') == name]
            empty = [t for t in tiles if observed.get(t, {}).get('occupancy') == 'empty']
            if len(survivors) == 1 and len(empty) == len(tiles)-1:
                self.ledger.record('merge_resolved', round=state['round'], unit=name,
                                   tile=survivors[0], cleared=empty)
                for tile in empty:
                    self.scanner.field_samples.pop(tile, None)
                state['board'] = self.ledger.board()

    def observe(self):
        with self.guard:
            return self.sample()[0]

    def strategy_catalog(self):
        context = (self.opening_intel or {}).get('covenants') or availability({}, None, self.simulation)
        return {**self.simulation.info(), 'covenants': context, 'choices': catalog(context, self.simulation)}

    def select_strategy(self, name, backups, request_id, confirm=True):
        with self.guard:
            if not request_id or request_id in self.previous_ids or request_id in self.requests:
                return {'status': 'opening_request_id_required_or_used'}
            if self.input_session is None:
                return {'status': 'input_session_required'}
            cards = self.strategy_catalog()['choices']
            targets = []
            for key in [name, *(backups or [])[:2]]:
                card = lookup(cards, key)
                if card and card not in targets:
                    targets.append(card)
            if not targets:
                return {'status': 'unknown_strategy'}
            self.previous_ids.add(request_id)
            self.write_event({'event': 'opening_input', 'request_id': request_id, 'action': 'select_strategy',
                              'targets': [card['id'] for card in targets]})
            picker = StrategyPicker(self.window, self.input_session, self.observer, opening_phase)
            result = {'status': 'strategy_unverified', 'attempts': picker.attempts}
            started = time.monotonic()
            self.pending_strategy = None
            try:
                for card in targets:
                    deadline = min(started+36, time.monotonic()+15)
                    if time.monotonic() >= deadline:
                        break
                    selected = picker.choose(card, cards, deadline)
                    if selected:
                        self.pending_strategy = selected
                        result.update(status='selected', phase='strategy_selected', selected_strategy=selected)
                        if confirm:
                            response = self.opening('confirm_strategy', 'strategy_selected', None, request_id+'-confirm')
                            result['phase'] = response.get('phase')
                            if response.get('phase') == 'roster' and response.get('status') == 'phase_changed':
                                result['status'] = 'confirmed'
                            elif response.get('phase') in ('strategy', 'strategy_selected') and response['status'] in (
                                    'reobserve', 'strategy_detail_unverified', 'confirmation_unavailable'):
                                picker.attempts[-1]['reason'] = response['status']
                                result.pop('selected_strategy')
                                self.pending_strategy = None
                                result['status'] = 'strategy_unverified'
                                continue
                            else:
                                result['status'] = 'opening_phase_changed' if response['status'] == 'phase_changed' else response['status']
                        break
            except RuntimeError as error:
                result['status'] = str(error)
            result['duration_ms'] = round((time.monotonic()-started)*1000)
            self.write_event({'event': 'opening_result', 'request_id': request_id, 'result': result})
            return result

    def opening(self, action=None, phase=None, slot=None, request_id=None):
        with self.guard:
            frame = adjusted(self.window.capture())
            current = opening_phase(frame, self.observer.templates, self.observer)
            context = (self.opening_intel or {}).get('covenants')
            if not action:
                result = observe_opening(frame, self.observer, context)
                if current == 'intel':
                    self.remember_opening_intel(result)
                return result
            if current is None or current != phase:
                return {'status': 'opening_phase_changed', 'phase': current}
            if not request_id or request_id in self.previous_ids or request_id in self.requests:
                return {'status': 'opening_request_id_required_or_used'}
            if self.input_session is None:
                return {'status': 'input_session_required'}
            if action == 'select_strategy' and current in ('strategy', 'strategy_selected'):
                if type(slot) is not int:
                    return {'status': 'opening_slot_required'}
                return self.select_strategy(slot, [], request_id, confirm=False)
            if action == 'select_difficulty' and current == 'difficulty':
                return select_difficulty(self, request_id)
            if action == 'begin' and (current != 'difficulty' or not difficulty_selected(frame, self.observer)):
                return {'status': 'difficulty_unverified', 'phase': current}
            opening_point(current, action, slot)
            if action == 'begin':
                self.strategy = self.pending_strategy = self.pool_side = self.opening_intel = None
            if action == 'confirm_strategy':
                page = observe_opening(frame, self.observer, context)
                card = page.get('selected_strategy')
                if not card or (self.pending_strategy and card['id'] != self.pending_strategy['id']):
                    return {'status': 'strategy_detail_unverified', 'phase': current}
                if not page.get('confirm_enabled'):
                    return {'status': 'confirmation_unavailable', 'phase': current}
            if action == 'confirm_intel':
                intel = observe_opening(frame, self.observer)
                selected = intel['intel'].get('selected_pool')
                if self.pool_side and selected and self.pool_side != selected:
                    return {'status': 'pool_selection_mismatch', 'phase': current}
                self.remember_opening_intel(intel)
                context = self.opening_intel['covenants']
            self.previous_ids.add(request_id)
            self.write_event({'event': 'opening_input', 'request_id': request_id,
                              'phase': phase, 'action': action, 'slot': slot})
            self.input_session.request({'op': 'opening', 'phase': phase, 'action': action, 'slot': slot})
            if action in ('select_pool_left', 'select_pool_right'):
                self.pool_side = action.removeprefix('select_pool_')
            deadline = time.monotonic() + 3
            expected_transition = action.startswith('confirm_') or action == 'begin'
            while True:
                time.sleep(.2)
                frame = adjusted(self.window.capture())
                observed = opening_phase(frame, self.observer.templates, self.observer)
                advanced = observed == 'roster' if action == 'confirm_strategy' else observed and observed != current
                if not expected_transition or advanced or time.monotonic() >= deadline:
                    break
            if action == 'confirm_strategy' and observed == 'roster':
                self.strategy = card
                self.pending_strategy = None
            result = observe_opening(frame, self.observer, context)
            result['status'] = 'phase_changed' if observed and observed != current else 'reobserve'
            self.write_event({'event': 'opening_result', 'request_id': request_id, 'result': result})
            return result

    def remember_opening_intel(self, state):
        boss = next((entry for line in state['boss_text'] if (entry := boss_details(line))), None)
        intel = state.get('intel', {})
        covenants = availability(intel, intel.get('selected_pool') or self.pool_side, self.simulation)
        self.opening_intel = {'hwnd': self.window.hwnd, 'boss': boss, 'covenants': covenants,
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
            retries = 0
            # The heading may appear before the name animation finishes.
            for delay in (.25, .45):
                if not opened or report.get('round') != state['round']:
                    break
                names, leader = enemies_from_lines(report.get('lines', []))
                if leader or (names and report.get('panel_kind') != 'leader'):
                    break
                time.sleep(delay)
                frame = self.window.capture()
                retries += 1
                retry = self.observer.enemies(frame)
                if retry.get('round') == state['round']:
                    report = retry
            if report.get('round') != state['round']:
                return {'status': 'enemy_panel_round_unverified', 'report': report}
            report.update(panel_opened_by_tool=opened, retries=retries)
            report['enemies'], report['boss'] = enemies_from_lines(report['lines'])
            report['possible_groups'] = enemy_pool(self.simulation, state['round'])
            if report['panel_kind'] == 'leader':
                report['enemies'] = []
            identified = [e['name'] for e in report['enemies']]
            if report['boss']:
                identified.append(report['boss']['name'])
            report['unmatched_lines'] = [line for line in report['lines'] if not any(
                name in line or line in name for name in identified)]
            report['status'] = 'observed' if report['enemies'] or report['boss'] else 'enemy_names_unresolved'
            if report['boss'] and self.simulation.is_leader(state['round']):
                self.ledger.record('boss_context', round=state['round'], boss=report['boss'], source='enemy_preview')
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
                self.ledger.record('boss_context', round=state['round'], boss=boss, source='provided_from_game')
            if placements is not None:
                tiles = {tile['id']: tile for tile in self.catalog['map']['tiles']}
                cells = [p.grid or tiles.get(p.tile, {}).get('grid') for p in placements]
                if any(cell is None for cell in cells):
                    return {'status': 'placement_grid_required'}
                if len({p.tile for p in placements}) != len(placements) or len({tuple(c) for c in cells}) != len(cells):
                    return {'status': 'duplicate_placement'}
                self.reviewed_board = (self.ledger.run, self.board_key(state, placements), placements)
                self.ledger.record('board_review', round=state['round'],
                                   placements=[placement.model_dump(mode='json') for placement in placements])
                state['board'] = self.ledger.board()
            report = self.preflight(state)
            report['previous_battle'] = wave_report(self.ledger, state['round']-1)
            disabled = (self.ledger.latest('opening_intel') or {}).get('covenants', {}).get('disabled', [])
            report.update(reward_history=[dict(round=e['round'],choice=e['choice']) for e in self.ledger.events
                                          if e['event']=='chosen_reward'],
                          opportunities=opportunities(state, self.strategy, disabled), guidance=guidance(self.simulation),
                          state_rev=state['state_rev'])
            board = placements if placements is not None else [Placement(**p) for p in state['board']['placements']]
            keys = {c['name'] for c in assistant_data('covenants')['covenants']}
            layers = self.observer.covenant_layers(self.window.capture(), keys) if board else {}
            report['observed_layers'] = layers
            report['field_operators'] = actor_profiles(state['board']['placements'], layers)
            if report.get('boss') and state.get('round'):
                forecast = report['coverage'] if self.simulation.is_leader(state['round']) else estimate_coverage(
                    self.catalog, report['map_id'], self.simulation.leader, report['boss']['id'], board, [], self.simulation)
                report['planning'] = growth_plan([p.model_dump() for p in board], [c['name'] for c in state['shop'] if c['name']],
                                                 state['board']['tracked_reserves'], layers, report['boss']['id'], forecast, self.strategy,
                                                 state['board'].get('elite_reserves'), self.simulation, state['round'])
            return report

    @staticmethod
    def board_key(state, placements):
        return (state['round'], state['remaining'],
                tuple(sorted((p.tile, p.unit, p.facing, p.elite) for p in placements)))

    def review_sprites(self, state):
        scan = self.scan('board', True)
        placements = [Placement(**p) for p in state['board']['placements']]
        confirmed = {e['tile']: e['unit'] for e in scan.get('entries', []) if e['unit']}
        expected = {p.tile: p.unit for p in placements}
        matches = sum(confirmed.get(t) == u for t, u in expected.items())
        consistent = (scan.get('round') == state['round'] and matches == len(expected)
                      and confirmed == expected and state['remaining'] is not None
                      and matches + state['remaining'] in (8, 9))
        self.reviewed_board = (self.ledger.run, self.board_key(state, placements), placements) if consistent else None
        self.ledger.record('sprite_review', round=state['round'], matches=matches, expected=len(expected),
                           consistent=consistent, conflicts=scan.get('conflicts'))
        return scan

    def preflight(self, state):
        number = state['round']
        scout = self.ledger.latest('wave_scout', number)
        boss_context = self.ledger.latest('boss_context', 15 if number == 15 else None)
        boss = boss_context['boss'] if boss_context else None
        prior_map = next((event['map_id'] for event in reversed(self.ledger.events)
                          if event.get('map_id')), None)
        map_id = state['map_id'] or prior_map
        board = [Placement(**entry) for entry in state['board']['placements']]
        board_reviewed = (self.reviewed_board is not None and
                          self.reviewed_board[:2] == (self.ledger.run, self.board_key(state, board)))
        candidates = set(state['board']['tracked_reserves'])
        funds = state.get('funds')
        candidates.update(card['name'] for card in state['shop'] if card['name'] and
                          funds is not None and card['cost'] is not None and card['cost'] <= funds)
        coverage = estimate_coverage(self.catalog, map_id, number, boss['id'] if boss and self.simulation.is_leader(number) else None,
                                     board, candidates, self.simulation)
        if coverage.get('status') == 'estimated':
            held = state['board']['tracked_reserves']
            coverage['boss_swap_options'] = [opt for opt in coverage['boss_swap_options']
                                             if held.get(opt['expected_unit'])]
            coverage['after_retreat'] = full_board_changes(state, coverage)
            coverage.pop('open_boss_targets', None)
            if state.get('remaining') == 0:
                for key in ('deploy_options', 'placement_candidates', 'calibrated_boss_candidates'):
                    coverage[key] = {} if key == 'deploy_options' else []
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
        if self.simulation.is_leader(number) and variants and any(not variant['boss_route_or_hitbox_known'] for variant in variants):
            alerts.append('boss_geometry_unverified')
        needs_review = self.simulation.is_leader(number) and (not boss or not board_reviewed or coverage['status'] != 'estimated'
                                       or 'no_estimated_boss_coverage' in alerts
                                       or 'boss_geometry_unverified' in alerts
                                       or 'uncovered_air_route' in alerts
                                       or 'scouted_air_missing_from_catalog_paths' in alerts)
        report_status = 'needs_review' if needs_review else 'estimated' if coverage['status'] == 'estimated' else 'partial'
        return {'status': report_status,
                **self.simulation.info(), 'round': number, 'map_id': map_id, 'boss': boss, 'funds': funds,
                'remaining': state.get('remaining'), 'board_reviewed': board_reviewed,
                'alerts': alerts, 'coverage': coverage}

    def read_effect_layers(self, state, frame, targets):
        if not targets or state['phase'] != 'rest' or not state.get('shop_open'):
            return {}
        try:
            catalog = {c['name'] for c in assistant_data('covenants')['covenants']}
            return self.observer.covenant_layers(frame, catalog, targets)
        except (OSError, ValueError, RuntimeError, cv2.error, KeyError):
            return {}

    def record_action(self, request_id, action, before, after, verified):
        funds_before = before['funds']
        funds_after = after['funds'] if before['round'] == after['round'] else None
        spend = None
        if action.op in ('buy', 'confirm_purchase', 'refresh', 'upgrade', 'use_strategy'):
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
            if unit in equipment() or unit in self.catalog.get('equipment', {}):
                product_kind = 'equipment'
        placement = None
        if action.op in ('deploy', 'swap') and verified:
            placement = {'unit': action.expected_unit, 'tile': action.tile, 'facing': action.facing}
            preview = self.ledger.latest('placement_evidence', before['round'])
            if preview and preview.get('result')=='preview' and preview.get('state_rev') == before.get('state_rev') and all(
                    preview.get(k) == v for k,v in placement.items()):
                self.ledger.record('placement_evidence', round=before['round'], map_id=before.get('map_id'),
                                   camera=preview['camera'], size=preview['size'], result='landed', **placement,
                                   request_id=request_id, preview_at=preview['at'], state_rev=before.get('state_rev'))
        promoted = (verified and action.op in ('buy', 'confirm_purchase') and not before.get('free_recruit')
                    and after.get('free_recruit') and spend is not None and spend > 0)
        prediction = None
        if product_kind == 'unit':
            from mechanics import acquisition
            predicted, notes = acquisition(unit, before.get('shop_level'))
            if notes:
                prediction = dict(base=predicted or None, conditions=notes, free=before.get('free_recruit'),
                                  basis='catalog', pending=True)
        if action.op == 'choose_supply' and verified:
            reward = next((c for c in before.get('supply',[]) if c['slot']==action.slot),None)
            self.ledger.record('chosen_reward', request_id=request_id, round=after['round'], choice=reward)
        self.ledger.record('action', request_id=request_id, prediction=prediction, slot=action.slot,
                           state_rev=before.get('state_rev'), round=before['round'] or self.ledger.current_round,
                           op=action.op, unit=unit, product_kind=product_kind, funds_before=funds_before,
                           funds_after=funds_after, coins_spent=spend, placement=placement, verified=verified,
                           tile=action.tile, effect=action.effect, displaced_unit=action.expected_displaced_unit if action.op == 'swap' else None,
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

    def scan(self, zone, force=False):
        with self.guard:
            start = time.perf_counter()
            frame = adjusted(self.window.capture())
            if not self.observer.mode_matches(frame) or not self.observer.shop_expanded(frame):
                return {'status': 'shop_camera_required'}
            number = self.observer.round_number(frame, self.observer.matches(frame, 'shop_cyber'))
            if not number:
                return {'status': 'round_unknown'}
            return self.scan_frame(frame, number, zone, force, start)

    def scan_frame(self, frame, number, zone, force, start):
        result = self.scanner.scan(frame, number, zone, force)
        board = self.ledger.board() if self.ledger and self.ledger.current_round == number else {}
        tracked = {p['tile']: p for p in board.get('placements', [])}
        conflicts = []
        map_id = next((e['map_id'] for e in reversed(self.ledger.events) if e.get('map_id')), None) if self.ledger else None
        terrain = map_tiles(map_id, number, self.simulation)
        for row in result['entries']:
            key = row.get('tile', row.get('slot'))
            row['instance'] = f'{zone}:{number}:{key}'
            row['sources'] = {'unit': row['source'] if row['unit'] else 'unknown',
                              'elite': 'unknown', 'facing': 'unknown', 'equipment': 'unknown'}
            if zone == 'board':
                row['terrain'] = terrain.get(key, {}).get('terrain')
                if row['facing']:
                    row['sources']['facing'] = 'arrow_estimate'
                prior = tracked.get(key, {})
                if row['unit'] and row['unit'] == prior.get('unit'):
                    for field in ('elite', 'facing', 'equipment'):
                        if field in prior and row[field] is None:
                            row[field] = prior[field]
                            row['sources'][field] = 'ledger'
                elif board and (row['unit'] or prior):
                    conflicts.append(dict(tile=key, expected=prior.get('unit'), seen=row['unit']))
        result.update(status='ok', round=number, zone=zone, conflicts=conflicts,
                      camera='leader' if self.simulation.is_leader(number) else 'normal',
                      total_ms=round((time.perf_counter()-start)*1000))
        return result

    def rebuild(self, force=True):
        with self.guard:
            start = time.perf_counter()
            state, frame = self.sample()
            if state['phase'] != 'rest' or not state['shop_open'] or not state.get('round'):
                return {'status': 'shop_camera_required'}
            result = {'status': 'ok', 'state': state, 'at': datetime.now().astimezone().isoformat()}
            for area in ('bench', 'board'):
                if time.perf_counter()-start >= 5:
                    result['status'] = 'partial_timeout'
                    break
                result[area] = self.scan_frame(frame, state['round'], area, force, time.perf_counter())
                result[area]['state_rev'] = state['state_rev']
            result['total_ms'] = round((time.perf_counter()-start)*1000)
            if result['total_ms'] >= 5000:
                result['status'] = 'partial_timeout'
            return result

    def inventory(self, detail_limit=None):
        with self.guard:
            state, frame = self.sample()
            if not state.get('shop_open') or state.get('phase') != 'rest':
                return {'status': 'expected_rest_phase'}
            items = []
            reads = 0
            leader = self.simulation.is_leader(state['round'])
            for slot in state.get('item_slots', []):
                x, y = item_point(slot,leader)
                icon = adjusted(frame)[y-56:y+12,x-39:x+39].copy()
                key = (self.ledger.run,leader,slot)
                cached = self.item_cache.get(key)
                if (detail_limit and cached and cv2.absdiff(icon,cached[0]).mean() < 2.0 and icon.std()>20):
                    name = cached[1]
                    items.append(dict(item_slot=slot,name=name,data=item_info(name),source='icon_cache_reverify_before_use'))
                    continue
                if detail_limit and reads>=detail_limit:
                    items.append(dict(item_slot=slot,name=None,source='deferred'))
                    continue
                try:
                    reads += 1
                    name = item_detail(self, frame, state['round'], slot)
                    self.item_cache[key] = (icon,name)
                    items.append({'item_slot': slot, 'name': name, 'data': item_info(name), 'source':'detail'})
                except RuntimeError as error:
                    items.append({'item_slot': slot, 'error': str(error)})
                    break
                frame = self.window.capture()
            return {'status': 'observed' if all(i.get('name') for i in items) else 'partial',
                    'items': items, 'round': state['round'], 'detail_reads': reads}

    def field_detail(self, frame, number, tile, expected):
        point = TILES[tile]['point']
        if self.simulation.is_leader(number):
            point = TILES[tile].get('boss_point', point if TILES[tile].get('boss_only') else [point[0]+52, point[1]])
        self.click(frame, point)
        self.cancel.wait(.45)
        detail = adjusted(self.window.capture())
        if not retreat_button(detail) or not self.observer.detail_unit_matches(detail, expected):
            if not self.observer.shop_expanded(detail):
                self.open_shop()
                time.sleep(.45)
            raise RuntimeError('field_identity_unverified')
        return detail

    def plan_retreat(self, action, state, frame):
        tile, name = action.tile, action.expected_unit
        if tile not in TILES or not name or not any(
                p['tile'] == tile and p['unit'] == name for p in state['board']['placements']):
            raise ValueError('field_identity_mismatch')
        if sum(state['board']['tracked_reserves'].values()) >= 10:
            raise ValueError('bench_full')
        number = state['round']
        before = self.scanner.scan(frame, number, 'bench')['entries']
        prior = {r['slot'] for r in before if r['occupancy'] != 'empty'}
        if len(prior) >= 10:
            raise ValueError('bench_space_unverified')

        def send():
            self.field_detail(frame, number, tile, name)
            if not self.cancel.is_set():
                self.input_session.request({'op': 'retreat'})

        def confirmed(new, image):
            if (new['phase'] != 'rest' or not new['shop_open'] or new['round'] != number or
                    new['remaining'] != state['remaining'] + 1):
                return False
            bench = self.scanner.scan(image, number, 'bench', True)['entries']
            returned = [r for r in bench if r['slot'] not in prior and r['occupancy'] != 'empty']
            if len(returned) != 1 or returned[0]['unit'] not in (name, None):
                return False
            if returned[0]['unit'] == name:
                return True
            # The shop controls can obscure the rightmost sprite. The detail identity
            # was checked before Q. Require a new badge and disappearance at source.
            field = self.scanner.scan(image, number, 'board', True)['entries']
            return returned[0]['badge'] >= .7 and any(
                r['tile'] == tile and r['occupancy'] == 'empty' for r in field)

        return send, confirmed

    def reposition(self, request_id, state_rev, action):
        # Check both placements before any withdrawal. Each child is journalled independently.
        state = self.observe()
        if state['state_rev'] != state_rev:
            return {'status': 'stale_state', 'state': state, 'completed': []}
        source = action.tile
        dest = source if action.op == 'rotate' else action.destination
        swap = action.op == 'swap_field'
        board = {p['tile']: p for p in state['board']['placements']}
        tiles = map_tiles(state.get('map_id'), state['round'], self.simulation)
        if (action.op not in state['available_actions'] or source not in board or source not in tiles
                or (action.op == 'rotate' and not action.facing)
                or (action.op == 'move' and source == dest)
                or (swap and action.expected_displaced_unit == action.expected_unit)
                or board[source]['unit'] != action.expected_unit or dest not in tiles
                or not usable_tile(tiles[dest], state['round'], self.simulation)
                or tiles[source]['terrain'] != tiles[dest]['terrain']
                or (dest != source and (dest in board) != swap)
                or (swap and (dest == source or board[dest]['unit'] != action.expected_displaced_unit))):
            return {'status': 'invalid_field_assignment', 'state': state, 'completed': []}
        steps = []
        before = self.scanner.scan(self.window.capture(), state['round'], 'bench', True)['entries']
        if sum(r['occupancy'] != 'empty' for r in before) > (8 if swap else 9):
            return {'status': 'bench_space_unverified', 'state': state, 'completed': []}
        targets = [(source, dest, action.facing or board[source]['facing'])]
        if swap:
            targets.append((dest, source, board[dest]['facing']))
        self.previous_ids.add(request_id)
        self.write_event({'event': 'begin', 'request_id': request_id, 'actions': [action.model_dump()]})
        status = 'ok'
        for op in ('retreat', 'deploy'):
            for old, new, facing in targets:
                unit = board[old]['unit']
                if self.cancel.is_set():
                    status = 'stopped'
                    break
                child = Action(op=op, tile=old, expected_unit=unit)
                if op == 'deploy':
                    bench = self.scanner.scan(self.window.capture(), state['round'], 'bench', True)['entries']
                    slots = [r['slot'] for r in bench if r['unit'] == unit and
                             before[r['slot']-1]['occupancy'] == 'empty']
                    if not swap and not slots:
                        slots = [r['slot'] for r in bench if r['unit'] is None and r['badge'] >= .7
                                 and before[r['slot']-1]['occupancy'] == 'empty']
                    if len(slots) != 1:
                        status = 'returned_slot_unverified'
                        break
                    child = Action(op=op, tile=new, expected_unit=unit, bench_slot=slots[0], facing=facing)
                res = self.apply(f'{request_id}-{len(steps)}', state['state_rev'], [child])
                state, status = res['state'], res['status']
                steps.append({'action': child.model_dump(exclude_none=True), 'status': status})
                if status != 'ok':
                    break
            if status != 'ok':
                break
        result = {'status': status, 'steps': steps, 'state': state,
                  'completed': [{'op': action.op, 'index': 0}] if status == 'ok' else []}
        if status != 'ok' and state.get('phase') == 'rest' and state.get('shop_open'):
            result['recovery'] = self.rebuild()
        self.write_event({'event': 'result', 'request_id': request_id, **result})
        return result

    def disputed_tiles(self, state):
        camera = 'leader' if self.simulation.is_leader(state['round']) else 'normal'
        return {e['tile']: e['preview_tile'] for e in self.ledger.events
                if e['event'] == 'preview_mismatch' and e['map_id'] == state.get('map_id')
                and e['camera'] == camera}

    def plan_deploy(self, action, state, frame):
        if action.tile in state.get('preview_mismatches', {}):
            raise ValueError('target_disagrees_with_observed_preview')
        if not action.bench_slot or not action.expected_unit or not action.facing or action.tile not in TILES:
            raise ValueError('deployment_requires_bench_slot_unit_calibrated_tile_and_facing')
        tile = map_tiles(state.get('map_id'), state['round'], self.simulation).get(action.tile)
        if not tile:
            raise ValueError('tile_unavailable_on_current_map')
        if not usable_tile(tile, state['round'], self.simulation):
            raise ValueError('deployment_tile_belongs_to_other_camera')
        swapping = action.op == 'swap'
        old = next((p['unit'] for p in state['board']['placements'] if p['tile'] == action.tile), None)
        if swapping:
            if not old or old != action.expected_displaced_unit or old == action.expected_unit:
                raise ValueError('swap_requires_matching_displaced_unit')
        elif old:
            raise ValueError('deployment_tile_already_occupied')
        boss_camera = self.simulation.is_leader(state['round'])
        x, y = tile.get('boss_point', tile['point']) if boss_camera else tile['point']
        drop = tile.get('boss_drop_point', tile['drop_point']) if boss_camera else tile['drop_point']
        area = (x-30, y-78, x+32, y+17)
        before = crop(adjusted(frame), area)

        def send():
            h, w = frame.shape[:2]
            self.input_session.request({'op': 'drag', 'size': [w, h],
                                        'from': bench_point(action.bench_slot, boss_camera),
                                        'to': drop})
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
                    self.ledger.record('placement_evidence', round=state['round'], map_id=state.get('map_id'),
                                       camera='leader' if boss_camera else 'normal', size=[pw,ph], tile=action.tile,
                                       facing=action.facing, unit=action.expected_unit, result='preview',
                                       state_rev=state.get('state_rev'))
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

    def plan_sell(self, action, state, frame):
        name = action.expected_unit
        if not action.bench_slot or not name or not state['board']['tracked_reserves'].get(name):
            raise ValueError('sell_requires_owned_reserve')
        if state['board']['tracked_reserves'].get(name, 0) > 1:
            matches = [r for r in self.scanner.scan(frame, state['round'], 'bench', True)['entries']
                       if r['slot'] == action.bench_slot and r['unit'] == name]
            if len(matches) != 1:
                raise ValueError('ambiguous_reserve_instance')
        source = list(bench_point(action.bench_slot, self.simulation.is_leader(state['round'])))

        def send():
            self.click(frame, source)
            self.cancel.wait(.45)
            selected = self.window.capture()
            image = adjusted(selected)
            if self.observer.detail_unit(image) != name:
                raise RuntimeError('reserve_identity_mismatch')
            # Locate the label on the selected reserve, never the shop or a field unit.
            region = crop(image, (510, 260, 1510, 800))
            labels = self.observer.ocr(region, use_det=True, use_cls=False, text_score=.85)
            points = [box.mean(axis=0) for word, box in zip(labels.txts or [], labels.boxes if labels.boxes is not None else [])
                      if word.strip() == '出售']
            if len(points) != 1 or self.cancel.is_set():
                raise RuntimeError('reserve_sell_button_unverified')
            x, y = points[0]
            self.click(selected, [510 + round(float(x)), 260 + round(float(y))])

        def confirmed(new, _):
            return (new['phase'] == 'rest' and new['round'] == state['round']
                    and new.get('funds') is not None and new['funds'] > state['funds']
                    and new['remaining'] == state['remaining'])
        return send, confirmed

    def plan(self, action, state, frame):
        op = action.op
        if op not in state['available_actions']:
            raise ValueError('action_unavailable')
        if op == 'resolve_equipment':
            panel = state['replacement']
            if action.slot not in (None,1,2) or not state.get('round'):
                raise ValueError('invalid_equipment_option')
            if action.slot and (not panel['unit'] or not panel['data'] or
                    action.expected_unit != panel['unit'] or action.effect != panel['incoming']
                    or not all(r['data'] for r in panel['worn'])
                    or action.expected_displaced_unit != panel['worn'][action.slot-1]['name']):
                raise ValueError('equipment_target_unverified')
            prior = self.ledger.latest('equipment_resolution',state['round'])
            if action.slot and prior and prior['panel']==panel:
                raise ValueError('equipment_resolution_already_sent')
            def respond():
                self.input_session.request(dict(op=op, slot=action.slot, panel=[panel['unit'],panel['incoming'],*[r['name'] for r in panel['worn']]]))
                self.ledger.record('equipment_resolution',round=state['round'],slot=action.slot,panel=panel,
                                   outcome='awaiting_equipped_item_check' if action.slot else 'cancel_requested')
                time.sleep(.52)
            return respond, lambda new,_: new['phase']=='rest' and new['round']==state['round']
        if op == 'choose_supply':
            card = next((c for c in state['supply'] if c['slot'] == action.slot), None)
            if not card or card['name'] != action.effect or not card['effect']:
                raise ValueError('supply_mismatch')
            return (lambda: self.input_session.request(dict(op=op, slot=action.slot, effect=action.effect)),
                    lambda new, _: new['phase'] == 'rest' and new['round'] in (state['round'], state['round']+1))
        if op in ('use_strategy', 'use_item'):
            return plan_effect(self, action, state, frame)
        if op == 'retreat':
            return self.plan_retreat(action, state, frame)
        if op == 'sell':
            return self.plan_sell(action, state, frame)
        if op in ('deploy', 'swap'):
            return self.plan_deploy(action, state, frame)
        if op == 'cancel_deployment':
            tile = state['preview_tile']
            def cancel_preview():
                if self.input_session is not None:
                    try:
                        return self.input_session.request({'op': op, 'tile': tile})
                    except RuntimeError as error:
                        if str(error) != 'input_not_allowed':
                            raise
                x, y = TILES[tile]['orientation_center']
                self.click(frame, (x-218, y-182))
            return (cancel_preview,
                    lambda new, _: new['phase'] == 'rest' and new['round'] == state['round'])
        if op == 'open_shop':
            return self.open_shop, lambda new, _: new['phase'] == 'rest' and new['shop_open']
        if op == 'close_shop':
            return (lambda: self.click(frame, BUTTONS[op]),
                    lambda new, _: new['phase'] == 'rest' and not new['shop_open'])
        if op == 'ready':
            return (lambda: self.click(frame, BUTTONS[op]),
                    lambda new, _: new['mode'] == self.simulation.mode and (
                        new['phase'] in ('combat', 'ready_confirmation') or
                        new['round'] is not None and state['round'] is not None and new['round'] > state['round']))
        if op == 'confirm_ready':
            if self.input_session is None:
                raise ValueError('input_session_required')
            return (lambda: self.input_session.request({'op': 'confirm_ready'}),
                    lambda new, _: new['mode'] == self.simulation.mode and new['phase'] != 'ready_confirmation')
        if op == 'confirm_purchase':
            card = state['purchase']
            if (action.slot != card['slot'] or not action.expected_unit or
                    state['round'] is None):
                raise ValueError('purchase_confirmation_mismatch')
            if action.expected_unit != card['name'] and not (
                    card['name'] == action.expected_unit+'人'
                    and card['name'] not in assistant_data('operator_profiles')['operators']
                    and action.expected_unit in assistant_data('operator_profiles')['operators']
                    and self.observer.detail_unit_matches(adjusted(frame), action.expected_unit)):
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
            if op == 'refresh':
                if state.get('free_recruit'):
                    raise ValueError('free_recruit_pending')
                latest = self.ledger.latest('action', state['round'])
                if (latest and latest.get('op') == 'refresh' and not latest.get('verified')
                        and latest.get('coins_spent') and not any(card['name'] for card in state['shop'])):
                    raise ValueError('refresh_charged_reobserve_shop')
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
            if (new['phase'] != 'rest' or new['round'] != state['round'] or
                    not new['shop_open'] or new['funds'] != expected_funds):
                return False
            if op in ('buy', 'confirm_purchase'):
                return (new['phase'] == 'rest' and new['round'] == state['round'] and
                        ((len(new['shop']) >= action.slot and new['shop'][action.slot - 1]['name'] is None)
                         or (cost == 0 and state.get('free_recruit') and not new.get('free_recruit'))
                         or (cost > 0 and not state.get('free_recruit') and new.get('free_recruit'))))
            if op == 'refresh':
                return new['shop'] != state['shop'] and any(card['name'] for card in new['shop'])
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
        if len(actions) != 1 and any(a.op in ('choose_supply', 'use_item', 'use_strategy', 'retreat') for a in actions):
            raise ValueError('effect_requires_own_batch')
        if len(actions) != 1 and any(a.op == 'sell' for a in actions):
            raise ValueError('sell_requires_own_batch')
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
            if any(a.op in ('move', 'rotate', 'swap_field') for a in actions):
                if len(actions) != 1:
                    raise ValueError('field_operation_requires_own_batch')
                result = self.reposition(request_id, state_rev, actions[0])
                self.requests[request_id] = (signature, result)
                return result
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
            failure_stage = 'before_input'
            failure_reason = None
            batch_started = time.perf_counter()
            # Journal intent first; after any ambiguous input, rescan rather than replay.
            self.write_event({'request_id': request_id, 'event': 'begin', 'actions': signature[1]})
            for i, action in enumerate(actions):
                try:
                    if i and state.get('free_recruit') and not before_action.get('free_recruit'):
                        raise ValueError('reobserve_after_promotion')
                    if i and action.op in ('deploy', 'swap') and any(
                            r['op'] in ('buy', 'confirm_purchase') for r in records):
                        seen = self.scanner.scan(frame, state['round'], 'bench', True)['entries']
                        slots = [r['slot'] for r in seen if r['unit'] == action.expected_unit]
                        if len(slots) == 1 and state['board']['tracked_reserves'].get(action.expected_unit) == 1:
                            action = action.model_copy(update={'bench_slot': slots[0]})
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
                    coverage = preflight.get('coverage', {})
                    self.ledger.record('combat_start', round=state['round'], paths=coverage.get('variants', []),
                                       unhealed=coverage.get('unhealed_tiles'), board=state['board']['placements'],
                                       map_id=state.get('map_id'))
                if action.op == 'confirm_ready' and self.simulation.is_leader(self.ledger.current_round):
                    prior = self.ledger.latest('preflight', self.ledger.current_round)
                    if not prior or not prior.get('allowed'):
                        reason = (action.override_reason or '').strip() or None
                        if not reason:
                            status = 'preflight_needs_review'
                            break
                        self.ledger.record('preflight', round=self.ledger.current_round,
                                           report={'status': 'manually_reviewed_confirmation'},
                                           override_reason=reason, allowed=True)
                targets = set()
                if action.op == 'buy' and action.expected_unit:
                    targets.update(acquisition(action.expected_unit, state.get('shop_level'))[0])
                elif action.op in ('deploy', 'swap', 'retreat', 'sell') and action.expected_unit:
                    targets.update(affiliations(action.expected_unit))
                    if action.expected_displaced_unit:
                        targets.update(affiliations(action.expected_displaced_unit))
                read_start = time.perf_counter()
                baseline = self.read_effect_layers(state, frame, targets) if targets else {}
                before_ms = round((time.perf_counter()-read_start)*1000)
                before_action = state
                verified_action = False
                failure_stage = 'input_or_verification'
                try:
                    action_started = time.perf_counter()
                    send()
                    failure_stage = 'verifying_effect'
                    deadline = time.monotonic() + (4 if action.op in ('ready', 'upgrade', 'choose_supply', 'resolve_equipment') else 1.5)
                    while not self.cancel.is_set():
                        self.cancel.wait(.10)
                        state, frame = self.sample()
                        if confirmed(state, frame):
                            if (action.op in ('buy', 'confirm_purchase') and not before_action.get('free_recruit')
                                    and not state.get('free_recruit') and time.monotonic() < deadline
                                    and ordinary_copies(before_action['board'], action.expected_unit) == 2):
                                continue
                            verified_action = True
                            records.append({'index': i, 'op': action.op,
                                            'duration_ms': round((time.perf_counter() - action_started) * 1000)})
                            if action.op in ('deploy', 'swap'):
                                records[-1].update(unit=action.expected_unit, tile=action.tile, bench_slot=action.bench_slot,
                                                   facing=action.facing, facing_source='input_gesture')
                            break
                        if time.monotonic() >= deadline:
                            status = 'effect_unconfirmed'
                            break
                    if self.cancel.is_set():
                        status = 'stopped_reobserve'
                except Exception as error:
                    status = 'effect_unconfirmed'
                    failure_reason = str(error)
                    if failure_reason in ('deployment_unit_not_verified', 'deployment_preview_not_verified'):
                        failure_stage = 'after_drag_before_facing'
                    try:
                        state, frame = self.sample()
                    except (RuntimeError, OSError):
                        pass
                    if (failure_reason == 'deployment_preview_not_verified' and action.op in ('deploy','swap')
                            and state.get('phase') == 'deployment_preview' and state.get('preview_tile')
                            and state['preview_tile'] != action.tile):
                        self.ledger.record('preview_mismatch', request_id=request_id, round=before_action['round'],
                            camera='leader' if self.simulation.is_leader(before_action['round']) else 'normal',
                            map_id=before_action.get('map_id'), tile=action.tile, preview_tile=state['preview_tile'])
                    self.write_event({'request_id': request_id, 'event': 'input_error', 'error': str(error)})
                if verified_action and action.op in ('deploy', 'swap') and state.get('shop_open'):
                    self.scanner.remember_field(frame, state['round'], action.tile, action.expected_unit)
                if verified_action and action.op == 'retreat':
                    self.scanner.field_samples.pop(action.tile, None)
                self.record_action(request_id, action, before_action, state, verified_action)
                if verified_action and targets and state.get('round') == before_action.get('round'):
                    read_start = time.perf_counter()
                    after_layers = self.read_effect_layers(state, frame, targets)
                    delta = {key:after_layers[key]-baseline[key] for key in targets
                             if None not in (baseline.get(key), after_layers.get(key))}
                    self.ledger.record('effect_layers', round=state['round'], request_id=request_id,
                        op=action.op, slot=action.slot, unit=action.expected_unit, tile=action.tile,
                        before=baseline, after=after_layers, delta=delta,
                        read_ms=before_ms+round((time.perf_counter()-read_start)*1000))
                state['board'] = self.ledger.board()
                if state['board']['pending_merges'] and state['phase'] == 'rest' and state.get('shop_open'):
                    self.resolve_merges(state, frame)
                if status != 'ok':
                    break
                failure_stage = 'before_input'
            result = {'status': status, 'completed': records, 'state': state,
                      'duration_ms': round((time.perf_counter() - batch_started) * 1000)}
            if status != 'ok':
                result['failure'] = {'index': i, 'op': action.op, 'stage': failure_stage,
                                     'reason': failure_reason or status, 'unattempted': len(actions)-i-1}
            if status == 'effect_unconfirmed' and action.op == 'refresh':
                if (state.get('round') == before_action.get('round') and state.get('funds') is not None
                        and before_action.get('funds') is not None and state['funds'] < before_action['funds']):
                    result['failure'].update(reason='refresh_charged_reobserve_shop',
                                             debited=before_action['funds']-state['funds'])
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
