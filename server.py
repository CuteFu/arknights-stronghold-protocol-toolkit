import json
import sys
import threading
from typing import Any

from mcp.server.fastmcp import FastMCP

from battle import Action, Battle, ROOT
from defense import Placement, analyze
from input_session import InputSession
from recognition import adjusted, crop
from routes import round_routes
from window import GameWindow

app = FastMCP('arknights-stronghold-protocol-mcp')
setup_lock = threading.Lock()
session = None
input_session = InputSession()
catalog = json.loads((ROOT / 'assets' / 'current.json').read_text(encoding='utf-8'))


def battle():
    global session
    with setup_lock:
        if session is None:
            session = Battle(input_session=input_session)
        return session


@app.tool()
def diagnose() -> dict[str, Any]:
    """Check game window, foreground focus, and whether its Windows token is readable."""
    return GameWindow().status()


@app.tool()
def observe() -> dict[str, Any]:
    """Read the active Speed Simulation as JSON. Null fields are unknown."""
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
def inspect(kind: str, name: str = '') -> dict[str, Any]:
    """Query the current season catalog (map, unit, enemy) or OCR an already open detail panel."""
    if kind == 'map':
        return catalog['map']
    if kind == 'wave':
        current = battle()
        with current.guard:
            return current.observer.enemies(current.window.capture())
    if kind == 'equipment':
        entry = catalog.get('equipment', {}).get(name)
        return {'season': catalog['season'], 'name': name, 'data': entry,
                'status': 'known' if entry else 'unknown'}
    if kind in ('unit', 'enemy'):
        entries = catalog['units' if kind == 'unit' else 'enemies']
        entry = entries.get(name)
        return {'season': catalog['season'], 'name': name, 'data': entry,
                'status': 'known' if entry else 'unknown'}
    if kind == 'detail_text':
        current = battle()
        with current.guard:
            frame = adjusted(current.window.capture())
            lines = current.observer.read(crop(frame, (0, 100, 1920, 1080)), detect=True)
        return {'status': 'unverified_ocr', 'lines': lines}
    raise ValueError('unknown_inspection_kind')


@app.tool()
def analyze_defense(placements: list[Placement], enemies: list[str]) -> dict[str, Any]:
    """Analyze supplied placements and enemy roster against the current season catalog."""
    return analyze(catalog, placements, enemies)


@app.tool()
def get_round_routes(round_number: int, map_id: str = 'desert-01', boss_id: str | None = None) -> dict[str, Any]:
    """Read single-player Speed Simulation enemy paths from the local season catalog."""
    return round_routes(map_id, round_number, boss_id)


@app.tool()
def scout_wave() -> dict[str, Any]:
    """Read the yellow enemy preview for this rest phase and restore its previous visibility."""
    return battle().scout_wave()


@app.tool()
def opening(action: str | None = None, phase: str | None = None, slot: int | None = None,
            request_id: str | None = None) -> dict[str, Any]:
    """Observe Speed Simulation setup, or operate a recognized setup phase using its action and slot."""
    return battle().opening(action, phase, slot, request_id)


@app.tool()
def prepare_round(boss_id: str | None = None, placements: list[Placement] | None = None) -> dict[str, Any]:
    """Estimate air and boss coverage. Supply only boss and placements verified in the game."""
    return battle().prepare_round(boss_id, placements)


@app.tool()
def round_ledger(round_number: int | None = None) -> dict[str, Any]:
    """Read this match's purchases, spend, observed board moves and boss battle samples."""
    current = battle()
    with current.guard:
        current.sample()
        return current.ledger.summary(round_number)


@app.tool()
def apply(request_id: str, state_rev: int, actions: list[Action]) -> dict[str, Any]:
    """Execute guarded actions. For deploy pass bench_slot (from right), expected_unit, tile and facing. Swap also needs expected_displaced_unit."""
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
