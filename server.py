import json
import sys
import threading
from typing import Any

from mcp.server.fastmcp import FastMCP

from battle import Action, Battle, ROOT
from simulation import SPEED, Simulation
from defense import Placement, analyze
from input_session import InputSession
from recognition import adjusted, crop
from routes import DATA, assistant_data, round_routes
from window import GameWindow
from deployment import TILES, map_tiles
from planning import item_info, equipment
from experience import similar
from lifecycle import transition
from strategy import availability, catalog as strategy_cards

app = FastMCP('arknights-stronghold-protocol-mcp')
setup_lock = threading.Lock()
session = None
simulation = SPEED
input_session = InputSession()
catalog = json.loads((ROOT / 'assets' / 'current.json').read_text(encoding='utf-8'))


def battle():
    global session
    with setup_lock:
        if session is None:
            session = Battle(input_session=input_session, simulation=simulation)
        return session


@app.tool()
def configure_simulation(mode: str = 'speed', level: int | None = None) -> dict[str, Any]:
    """Select speed or standard with level 1–10 before setup. Does not click the game."""
    global simulation
    chosen = Simulation(mode, level)
    with setup_lock:
        if chosen != simulation:
            if session is not None:
                with session.guard:
                    session.simulation = session.observer.simulation = session.scanner.simulation = chosen
                    session.ledger = session.reviewed_board = session.opening_intel = None
                    session.strategy = session.pending_strategy = session.pool_side = None
                    session.scanner.map_id = None
                    session.scanner.cache.clear()
                    session.scanner.field_samples.clear()
                    session.previous_ids.update(session.requests)
                    session.requests.clear()
                    session.last_key = None
                    session.rev += 1
            simulation = chosen
            input_session.simulation = chosen
        return {'status': 'ok', **chosen.info()}


@app.tool()
def diagnose() -> dict[str, Any]:
    """Check game window, foreground focus, and whether its Windows token is readable."""
    return GameWindow().status()


@app.tool()
def observe() -> dict[str, Any]:
    """Read the active single-player simulation as JSON. Null fields are unknown."""
    return battle().observe()


@app.tool()
def start_input_session() -> dict[str, Any]:
    """Connect to the current game's worker, or report that the desktop launcher is needed."""
    return input_session.start()


@app.tool()
def end_input_session() -> dict[str, Any]:
    """End elevated control for this play session."""
    stop()
    input_session.end()
    return {'status': 'ended'}


@app.tool()
def inspect(kind: str, name: str = '', paired: str | None = None) -> dict[str, Any]:
    """Query the current season catalog (map, unit, enemy) or OCR an already open detail panel."""
    if kind == 'mechanisms':
        from mechanics import mechanism_index
        index = mechanism_index()
        if name:
            return {'unit': name, 'details': index['rows'].get(name), 'revision': index['revision']}
        return index
    if kind == 'map':
        if simulation == SPEED and not name:
            return catalog['map']
        fields = assistant_data('garrison_maps')['maps']
        if not name:
            return {**simulation.info(), 'maps': {m['id']: m['name'] for m in fields}}
        entry = next((m for m in fields if m['id'] == name or m['name'] == name
                      or (name == 'desert-01' and m['id'] == 'm01')), None)
        if not entry:
            return {'status': 'unknown_map'}
        return {**simulation.info(), **entry, 'tiles': list(map_tiles(entry['id'], 1, simulation).values())}
    if kind == 'wave':
        current = battle()
        with current.guard:
            return current.observer.enemies(current.window.capture())
    if kind == 'equipment':
        entry = item_info(name, paired)
        if name in catalog.get('equipment', {}):
            entry = {**(entry or {}), **catalog['equipment'][name]}
        return {'season': catalog['season'], 'name': name, 'data': entry,
                'status': 'known' if entry else 'unknown'}
    if kind in ('unit', 'enemy'):
        entries = catalog['units' if kind == 'unit' else 'enemies']
        entry = entries.get(name)
        try:
            records = assistant_data('operators')['operators'] if kind == 'unit' else assistant_data('enemies')
            detail = next((e for e in records if e.get('name') == name), None)
            if detail:
                entry = {**(entry or {}), **detail}
                if kind == 'unit':
                    profile = assistant_data('operator_profiles')['operators'].get(name, {})
                    entry.update(skill=profile.get('normalSkill'), elite_skill=profile.get('eliteSkill'),
                                 ranges=profile.get('normalRange'), rotated_out=name in catalog['rotated_out'])
        except (OSError, KeyError, ValueError):
            pass
        return {'season': catalog['season'], 'name': name, 'data': entry, 'source_directory': str(DATA),
                'status': 'known' if entry else 'unknown'}
    if kind == 'detail_text':
        current = battle()
        with current.guard:
            frame = adjusted(current.window.capture())
            lines = current.observer.read(crop(frame, (0, 100, 1920, 1080)), detect=True)
        return {'status': 'unverified_ocr', 'lines': lines}
    raise ValueError('unknown_inspection_kind')


@app.tool()
def scan_state(force: bool = True) -> dict[str, Any]:
    """Rebuild the board and bench from the exact same frame and observation."""
    return battle().rebuild(force)


@app.tool()
def scan_items() -> dict[str, Any]:
    """Inspect the names and effects of visible equipment in reserve."""
    return battle().inventory()


@app.tool()
def scan_bench(force: bool = False) -> dict[str, Any]:
    """Read ten reserve slots from the live shop camera."""
    return battle().scan('bench', force)


@app.tool()
def scan_board(force: bool = False) -> dict[str, Any]:
    """Read field sprites. Uncertain identities remain null."""
    return battle().scan('board', force)


@app.tool()
def inspect_operator(tile: str, expected_unit: str) -> dict[str, Any]:
    """Inspect a deployed operator and restore the shop."""
    current = battle()
    with current.guard:
        state, frame = current.sample()
        if tile not in TILES or not state['shop_open'] or not state['round']:
            return {'status': 'field_unavailable'}
        detail = current.field_detail(frame, state['round'], tile, expected_unit)
        try:
            lines = current.observer.read(detail[245:850, :715], detect=True)
            gear = current.observer.read(detail[700:1075, 135:620], detect=True)
            names = [name for name in equipment() if name in {x.strip() for x in gear}]
            return {'unit': expected_unit, 'lines': lines, 'equipment_lines': gear,
                    'visible_equipment': [item_info(n) for n in names], 'profile': inspect('unit', expected_unit)}
        finally:
            current.open_shop()


@app.tool()
def inspect_enemy(name: str) -> dict[str, Any]:
    """Match a named wave enemy to its season profile."""
    wave = scout_wave()
    leader = wave.get('boss') or {}
    matched = any(e.get('name') == name for e in wave.get('enemies', []))
    profile = leader if name == leader.get('name') else inspect('enemy', name) if matched else None
    return {'wave': wave, 'profile': profile, 'source': 'wave_and_catalog', 'matched': bool(profile)}


@app.tool()
def analyze_defense(placements: list[Placement], enemies: list[str]) -> dict[str, Any]:
    """Analyze supplied placements and enemy roster against the current season catalog."""
    return analyze(catalog, placements, enemies)


@app.tool()
def get_round_routes(round_number: int, map_id: str = 'desert-01', boss_id: str | None = None) -> dict[str, Any]:
    """Read single-player simulation enemy paths from the local season catalog."""
    return round_routes(map_id, round_number, boss_id, simulation)


@app.tool()
def scout_wave() -> dict[str, Any]:
    """Read the yellow enemy preview for this rest phase and restore its previous visibility."""
    return battle().scout_wave()


@app.tool()
def suspend(request_id: str) -> dict[str, Any]:
    """Save the current game from its rest phase and return to the event screen."""
    return transition(battle(), 'suspend', request_id)


@app.tool()
def resume(request_id: str) -> dict[str, Any]:
    """Reconnect and compare the shop and board against the recorded checkpoint."""
    return transition(battle(), 'resume', request_id)


@app.tool()
def finish(request_id: str) -> dict[str, Any]:
    """Leave a recognized results page for the single player home screen."""
    return transition(battle(), 'finish', request_id)


@app.tool()
def restart(request_id: str) -> dict[str, Any]:
    """Select the single-player simulation tile from the home screen."""
    return transition(battle(), 'restart', request_id)


@app.tool()
def opening(action: str | None = None, phase: str | None = None, slot: int | None = None,
            request_id: str | None = None) -> dict[str, Any]:
    """Observe single-player simulation setup, or operate a recognized setup phase using its action and slot."""
    return battle().opening(action, phase, slot, request_id)


@app.tool()
def strategy_catalog() -> dict[str, Any]:
    """List all current single-player simulation strategies with their effects and covenant applicability."""
    if session is None:
        context = availability({}, None, simulation)
        return {**simulation.info(), 'covenants': context, 'choices': strategy_cards(context, simulation)}
    return session.strategy_catalog()


@app.tool()
def select_strategy(name: str, request_id: str, backups: list[str] | None = None,
                    confirm: bool = True) -> dict[str, Any]:
    """Select by strategy name, initiator or ID, with up to two backups. Verify the detail before confirming."""
    return battle().select_strategy(name, backups, request_id, confirm)


@app.tool()
def prepare_round(boss_id: str | None = None, placements: list[Placement] | None = None) -> dict[str, Any]:
    """Estimate air and boss coverage. Supply only boss and placements verified in the game."""
    return battle().prepare_round(boss_id, placements)


@app.tool()
def placement_options(state_rev: int, unit: str, tile: str | None = None, facing: str | None = None,
                      source_tile: str | None = None, elite: bool = False) -> dict[str, Any]:
    """Compare every tile and facing, including occupied or geometry-only targets. No inputs."""
    from defense import estimate_coverage, FACINGS
    current = battle()
    with current.guard:
        state = current.observe()
        if state_rev != state['state_rev'] or state['phase'] != 'rest':
            return {'status': 'stale_state'}
        if facing and facing not in FACINGS:
            return {'status': 'invalid_facing'}
        n = state['round']
        boss = (current.ledger.latest('boss_context', 15 if n == 15 else None) or {}).get('boss') or {}
        result = estimate_coverage(current.catalog, state['map_id'], n,
            boss.get('id') if current.simulation.is_leader(n) else None,
            [Placement(**p) for p in state['board']['placements']], [unit], current.simulation,
            dict(unit=unit, tile=tile, facing=facing, source_tile=source_tile, elite=elite))
        return dict(result, state_rev=state_rev, remaining=state['remaining'])


@app.tool()
def compare_economy(state_rev: int, horizon: int = 3, options: list[dict] | None = None) -> dict[str, Any]:
    """Read-only budgets. Options: hold, upgrade, sell_upgrade(unit), refresh(count), buy(slot)."""
    from planning import compare_economy as forecast
    current = battle()
    with current.guard:
        view = current.observe()
        if view['state_rev'] != state_rev or view['phase']!='rest' or not view.get('shop_open'):
            return dict(status='stale_state')
        return forecast(view,current.strategy,horizon,options)


@app.tool()
def compare_lineup(state_rev: int, remove: list[str], add: list[str]) -> dict[str, Any]:
    """Compare hypothetical base covenant changes for removed tiles and added operator names."""
    from mechanics import compare_lineup as compare
    current = battle()
    with current.guard:
        state = current.observe()
        if state_rev != state['state_rev'] or state['phase'] != 'rest':
            return {'status': 'stale_state'}
        disabled = (current.ledger.latest('opening_intel') or {}).get('covenants', {}).get('disabled', [])
        return compare(state, remove, add, disabled)


@app.tool()
def record_plan(state_rev: int, model: str, plan: str) -> dict[str, Any]:
    """Record a model's short plan and the observed position for future comparisons."""
    current = battle()
    with current.guard:
        state = current.observe()
        if state_rev != state['state_rev'] or state['phase'] != 'rest':
            return dict(status='stale_state')
        ledger = current.ledger
        last = ledger.latest('decision_snapshot')
        if not model.strip() or not plan.strip() or last and last.get('model') != model:
            return dict(status='missing_plan_or_model_mismatch')
        if last and last.get('state_rev') == state_rev and last.get('plan') == plan[:500]:
            return dict(status='already_recorded')
        boss = (ledger.latest('boss_context', 15 if state['round']==15 else None) or {}).get('boss') or {}
        ledger.record('decision_snapshot', model=model, state_rev=state_rev, plan=plan[:500],
                      round=state['round'], map_id=state['map_id'], boss=boss.get('name'),
                      strategy=(current.strategy or {}).get('name'), funds=state['funds'],
                      shop_level=state.get('shop_level'), units=[p['unit'] for p in state['board']['placements']])
        return dict(status='recorded', run=ledger.run)


@app.tool()
def record_reflection(run: str, model: str, note: dict[str, Any]) -> dict[str, Any]:
    """Save one postgame hypothesis with evidence_round, situation, choice, observed, hypothesis, alternative, check."""
    from experience import save_review
    current = battle()
    with current.guard:
        if not current.ledger or current.ledger.run != run:
            return dict(status='run_mismatch')
        return save_review(current.ledger, model, note)


@app.tool()
def past_matches(round_number: int, boss: str | None = None, strategy: str | None = None, model: str = 'codex') -> list[dict[str, Any]]:
    """Retrieve up to three similar completed matches in this revision."""
    current = battle()
    with current.guard:
        if current.ledger is None:
            current.observe()
        return similar(current.ledger, round_number, boss, strategy, model=model)


@app.tool()
def round_ledger(round_number: int | None = None) -> dict[str, Any]:
    """Read this match's purchases, spend, observed board moves and boss battle samples."""
    current = battle()
    with current.guard:
        current.sample()
        return current.ledger.summary(round_number)


@app.tool()
def apply(request_id: str, state_rev: int, actions: list[Action]) -> dict[str, Any]:
    """Execute guarded actions. For deploy pass bench_slot (from right), expected_unit, tile and facing. Swap also needs expected_displaced_unit. Sell one reserve per batch with bench_slot and expected_unit."""
    return battle().apply(request_id, state_rev, actions)


@app.tool()
def wait_for_change(state_rev: int, timeout: float = 15) -> dict[str, Any]:
    """Wait locally for an observed state change, for at most 25 seconds."""
    return battle().wait_for_change(state_rev, timeout)


@app.tool()
def stop() -> dict[str, Any]:
    """Stop the current batch between inputs and require a new observation."""
    if session is not None:
        session.cancel.set()
    return {'status': 'stop_requested'}


if __name__ == '__main__':
    if len(sys.argv) == 1:
        app.run(transport='stdio')
    else:
        functions = {'diagnose': diagnose, 'observe': observe, 'inspect': inspect}
        fn = functions[sys.argv[1]]
        print(json.dumps(fn(*sys.argv[2:]), ensure_ascii=False))
