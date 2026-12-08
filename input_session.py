"""Keep the elevated input worker bound to the game window across client restarts."""
import ctypes
import hmac
import json
import os
import secrets
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path
from functools import lru_cache
from simulation import Simulation, SPEED

import win32api
import win32event
import win32gui
import win32process
import winerror

from recognition import SHOP_RECTS, adjusted, Observer, rest_theme, template_matches
from deployment import FACINGS, TILES, facing_points, has_preview
from opening import opening_phase, opening_point, difficulty_rows, difficulty_selected, compact_roster
from strategy import scroll_thumb
from window import GameWindow
from scanning import retreat_button
from lifecycle import lifecycle_input
from effects import item_point, strategy_source, shop_target

ROOT = Path(__file__).resolve().parent
SESSION_DIR = Path(os.environ['LOCALAPPDATA']) / 'CodexArknightsInput'
BUTTONS = {'close_shop': (1781, 986), 'refresh': (1783, 696),
           'upgrade': (579, 983), 'ready': (1781, 171), 'enemy_preview': (1416, 49)}


def target_for(slot, confirm=False):
    x1, y1, x2, y2 = SHOP_RECTS[slot - 1]
    return ((x1 + x2) // 2, 1021 if confirm else (y1 + y2) // 2)


POINTS = frozenset(BUTTONS.values()) | {
    target_for(slot, confirm) for slot in range(1, len(SHOP_RECTS) + 1) for confirm in (False, True)
} | {(512, 50), (246, 556), (80, 556), (409, 556), (567, 556), (1550, 687),
     (580, 983), (336, 983), (92, 983)}


def playfield_point(point):
    return (isinstance(point, list) and len(point) == 2 and
            all(type(c) is int for c in point) and
            ((460 <= point[0] <= 1550 and 230 <= point[1] <= 570) or
             (220 <= point[0] <= 1425 and 671 <= point[1] <= 770)))


class Channel:
    def __init__(self, sock):
        self.sock = sock
        self.reader = sock.makefile('rb')

    def send(self, message):
        self.sock.sendall(json.dumps(message, ensure_ascii=False).encode('utf-8') + b'\n')

    def receive(self):
        raw = self.reader.readline(2049)
        if not raw or len(raw) > 2048 or not raw.endswith(b'\n'):
            raise ConnectionError('invalid_input_session_message')
        result = json.loads(raw)
        if not isinstance(result, dict):
            raise ConnectionError('invalid_input_session_message')
        return result

    def close(self):
        self.reader.close()


def game_identity():
    hwnd = win32gui.FindWindow(None, '明日方舟')
    if not hwnd:
        raise RuntimeError('game_window_missing')
    return hwnd, win32process.GetWindowThreadProcessId(hwnd)[1]


def session_path(hwnd, pid):
    return SESSION_DIR / f'{hwnd}-{pid}.json'


class InputSession:
    def __init__(self):
        self.identity = None
        self.simulation = SPEED
        self.guard = threading.RLock()

    def exchange(self, message):
        if self.identity is None:
            raise RuntimeError('input_session_required')
        try:
            endpoint = json.loads(session_path(*self.identity).read_text(encoding='utf-8'))
            with socket.create_connection(('127.0.0.1', endpoint['port']), timeout=5) as sock:
                channel = Channel(sock)
                try:
                    channel.send({**message, 'mode': self.simulation.mode, 'level': self.simulation.level, 'token': endpoint['token']})
                    reply = channel.receive()
                finally:
                    channel.close()
        except (OSError, ValueError, KeyError, TypeError, OverflowError) as error:
            raise RuntimeError('input_session_disconnected') from error
        return reply

    def request(self, message):
        with self.guard:
            reply = self.exchange(message)
            if reply.get('status') != 'ok':
                raise RuntimeError(reply.get('error', 'input_session_error'))
            return reply

    def start(self):
        with self.guard:
            self.identity = game_identity()
            try:
                return self.request({'op': 'ping'})
            except RuntimeError:
                return {'status': 'waiting_for_desktop_launcher'}

    def end(self):
        with self.guard:
            try:
                if self.identity is None:
                    self.identity = game_identity()
                self.request({'op': 'stop'})
            except RuntimeError:
                pass
            finally:
                self.identity = None


@lru_cache(maxsize=1)
def worker_observer(simulation):
    return Observer(simulation)


def run_input(message, assert_bound, window, templates):
    op = message.get('op')
    try:
        if op != 'ping':
            window.check_foreground()
            frame = window.capture()
            normalized = adjusted(frame)
            observer = worker_observer(Simulation.from_state(message))
            if op == 'lifecycle':
                assert_bound()
                lifecycle_input(window, normalized, templates, message.get('action'), observer)
                return {'status': 'ok', 'worker_pid': os.getpid()}
            if op == 'opening':
                phase = opening_phase(normalized, templates, observer)
                if phase is None or phase != message.get('phase'):
                    raise RuntimeError('opening_phase_changed')
                action = message.get('action')
                if phase == 'difficulty':
                    h, w = frame.shape[:2]
                    if action == 'begin' and not difficulty_selected(normalized, observer):
                        raise RuntimeError('difficulty_unverified')
                    if action == 'choose_level':
                        point = difficulty_rows(normalized, observer).get(observer.simulation.label)
                        if not point:
                            raise RuntimeError('difficulty_not_visible')
                        assert_bound()
                        window.click((round(point[0]*w/1920), round(point[1]*h/1080)))
                        return {'status': 'ok', 'worker_pid': os.getpid()}
                    if action == 'scroll_levels' and message.get('value') in (-1, 1):
                        assert_bound()
                        if observer.simulation == SPEED:
                            raise RuntimeError('wrong_difficulty_menu')
                        # Higher levels are above the centre. Selecting a neighbour recentres the list.
                        y = 321 if message['value'] > 0 else 723
                        window.click((round(w*1670/1920), round(h*y/1080)))
                        return {'status': 'ok', 'worker_pid': os.getpid()}
                if phase == 'intel' and observer.simulation != SPEED and not observer.mode_matches(normalized):
                    raise RuntimeError('simulation_mode_mismatch')
                if phase in ('strategy', 'strategy_selected') and action in ('wheel', 'scroll_to', 'strategy_card'):
                    selected = phase == 'strategy_selected'
                    first = 680 if selected else 1076
                    h, w = frame.shape[:2]

                    def pixel(x, y):
                        return round(x*w/1920), round(y*h/1080)

                    assert_bound()
                    value = message.get('value')
                    if type(value) != int:
                        raise RuntimeError('strategy_coordinate_invalid')
                    if action == 'wheel' and 1 <= abs(value) <= 12:
                        window.wheel(pixel(first+315, 590), value)
                    elif action == 'scroll_to' and 0 <= value <= 1000:
                        thumb = scroll_thumb(normalized, selected)
                        if not thumb:
                            raise RuntimeError('scroll_thumb_missing')
                        offset, height = thumb
                        x = 1434 if selected else 1830
                        window.drag(pixel(x, 157+offset+height/2),
                                    pixel(x, 167+height/2+(885-height)*value/1000), duration=260)
                    elif action == 'strategy_card' and 245 <= value <= 1000:
                        col = message.get('column')
                        if type(col) != int or not 0 <= col < 4:
                            raise RuntimeError('strategy_column_invalid')
                        window.click(pixel(first+210*col, value))
                    else:
                        raise RuntimeError('strategy_coordinate_invalid')
                    return {'status': 'ok', 'worker_pid': os.getpid()}
                point = opening_point(phase, action, message.get('slot'),
                                      phase == 'roster' and compact_roster(normalized, observer))
                assert_bound()
                h, w = frame.shape[:2]
                window.click((round(point[0]*w/1920), round(point[1]*h/1080)))
                return {'status': 'ok', 'worker_pid': os.getpid()}
            if op == 'choose_supply':
                slot = message.get('slot')
                cards = observer.supply(normalized)
                if (type(slot) is not int or not 1 <= slot <= len(cards) or not cards[slot-1]['effect']
                        or cards[slot-1]['name'] != message.get('effect')):
                    raise RuntimeError('supply_changed')
                assert_bound()
                h, w = frame.shape[:2]
                x = round((470+513*(slot-1))*w/1920)
                if not cards[slot-1]['selected']:
                    window.click((x, round(537*h/1080)))
                    time.sleep(.38)
                confirmed = observer.supply(adjusted(window.capture()))
                if len(confirmed) != 3 or not confirmed[slot-1]['selected']:
                    raise RuntimeError('supply_confirmation_mismatch')
                old, new = cards[slot-1], confirmed[slot-1]
                same_bounty = (old['kind'] == new['kind'] == '悬赏决策' and old['effect'] == new['effect']
                               and old['name'].rstrip('I') == new['name'].rstrip('I'))
                if new['name'] != message['effect'] and not same_bounty:
                    raise RuntimeError('supply_confirmation_mismatch')
                assert_bound()
                window.click((x, round(730*h/1080)))
                return {'status': 'ok', 'worker_pid': os.getpid()}
            if op == 'confirm_ready':
                if not any(template_matches(normalized, key, templates[key], .90)
                           for key in ('ready_modal', 'ready_summons', 'ready_instruction')):
                    raise RuntimeError('ready_confirmation_not_detected')
            elif not observer.mode_matches(normalized) or rest_theme(normalized, templates) is None:
                raise RuntimeError('input_requires_rest_phase')
            assert_bound()
            h, w = frame.shape[:2]
            if op in ('click', 'drag', 'face') and message.get('size') != [w, h]:
                raise RuntimeError('game_viewport_changed')

            def scale(point):
                x, y = point
                return round(x*w/1920), round(y*h/1080)

            if op == 'resolve_equipment':
                panel = observer.replacement(normalized)
                slot = message.get('slot')
                if (not panel or [panel['unit'],panel['incoming'],*[r['name'] for r in panel['worn']]] != message.get('panel')
                        or slot is not None and (type(slot) is not int or slot not in (1,2))):
                    raise RuntimeError('equipment_panel_changed')
                if slot is not None:
                    labels = panel.get('replacement_buttons', [])
                    if (not panel['data'] or not all(r['data'] for r in panel['worn']) or len(labels) != 2
                            or labels[2-slot] not in ('销毁并替换', '销毁井替换')):
                        raise RuntimeError('equipment_replacement_unverified')
                    if labels[slot-1] in ('销毁并替换', '销毁井替换'):
                        assert_bound()
                        window.click(scale((1285 if slot == 1 else 1685,893)))
                        time.sleep(.42)
                    # Confirm only the same unit, incoming item, worn pair and chosen slot.
                    assert_bound()
                    fresh = window.capture()
                    checked = observer.replacement(adjusted(fresh))
                    if (fresh.shape != frame.shape or not checked
                            or [checked['unit'],checked['incoming'],*[r['name'] for r in checked['worn']]] != message['panel']
                            or checked['replacement_buttons'][slot-1] != '确认销毁'
                            or checked['replacement_buttons'][2-slot] not in ('销毁并替换','销毁井替换')):
                        raise RuntimeError('equipment_confirmation_mismatch')
                assert_bound()
                window.click(scale((1846,284) if slot is None else (1285 if slot == 1 else 1685,893)))
            elif op in ('item_detail', 'use_item', 'use_strategy'):
                boss = message.get('boss', False)
                slot = message.get('slot')
                source = strategy_source() if op == 'use_strategy' else item_point(slot, boss)
                kind = message.get('kind')
                if op == 'item_detail' or (kind == 'click' and op == 'use_strategy'):
                    window.click(scale(source))
                elif kind == 'field' and message.get('tile') in TILES:
                    tile = TILES[message['tile']]
                    key = 'point' if op == 'use_strategy' else 'drop_point'
                    point = tile.get('boss_'+key, tile[key]) if boss else tile[key]
                    window.drag(scale(source), scale(point))
                elif op == 'use_strategy' and kind == 'shop' and type(slot) is int and 1 <= slot <= 6:
                    window.drag(scale(source), scale(shop_target(slot)))
                else:
                    raise RuntimeError('invalid_effect_target')
            elif op == 'click' and (tuple(message.get('point', [])) in POINTS or
                                  playfield_point(message.get('point'))):
                window.click(scale(message['point']))
            elif op == 'drag' and playfield_point(message.get('from')) and (
                    playfield_point(message.get('to')) or
                    any(message.get('to') == tile['drop_point'] for tile in TILES.values())):
                window.drag(scale(message['from']), scale(message['to']))
            elif op == 'face' and message.get('tile') in TILES and message.get('facing') in FACINGS:
                if not has_preview(normalized, message['tile']):
                    raise RuntimeError('deployment_preview_not_detected')
                source, target = facing_points(message['tile'], message['facing'])
                window.drag(scale(source), scale(target))
            elif op == 'cancel_deployment' and message.get('tile') in TILES:
                tile = message['tile']
                if not has_preview(normalized, tile):
                    raise RuntimeError('deployment_preview_not_detected')
                x, y = TILES[tile]['orientation_center']
                window.click(scale((x-218, y-182)))
            elif op == 'retreat' and retreat_button(normalized):
                window.press('Q')
            elif op == 'open_shop':
                if observer.enemy_panel(normalized):
                    assert_bound()
                    window.click(scale(BUTTONS['enemy_preview']))
                elif observer.read(normalized[975:1030,1720:1818]) == ['展开']:
                    assert_bound()
                    window.click(scale((1770,1005)))
                else:
                    window.press('A')
            elif op == 'confirm_ready':
                window.click(scale((1444, 727)))
            else:
                raise RuntimeError('input_not_allowed')
        return {'status': 'ok', 'worker_pid': os.getpid()}
    except (RuntimeError, TypeError, ValueError) as error:
        return {'status': 'error', 'error': str(error)}


def serve_input(listener, token, assert_bound, window, templates):
    listener.settimeout(1)
    while True:
        assert_bound()
        try:
            sock, _ = listener.accept()
        except TimeoutError:
            continue
        with sock:
            sock.settimeout(2)
            channel = Channel(sock)
            try:
                message = channel.receive()
                supplied = message.pop('token', None)
                if not isinstance(supplied, str) or not hmac.compare_digest(supplied.encode('utf-8'), token):
                    channel.send({'status': 'error', 'error': 'input_session_authentication_failed'})
                    continue
                assert_bound()
                if message.get('op') == 'stop':
                    try:
                        channel.send({'status': 'ok'})
                    except OSError:
                        pass
                    return
                channel.send(run_input(message, assert_bound, window, templates))
            except (OSError, ValueError):
                continue
            finally:
                channel.close()


def worker(hwnd, pid):
    import numpy as np

    def assert_bound():
        if game_identity() != (hwnd, pid):
            raise RuntimeError('game_window_changed')

    if not ctypes.windll.shell32.IsUserAnAdmin():
        raise RuntimeError('input_worker_not_elevated')
    mutex = win32event.CreateMutex(None, False, f'Local\\CodexArknightsInput-{hwnd}-{pid}')
    try:
        if win32api.GetLastError() == winerror.ERROR_ALREADY_EXISTS:
            return
        assert_bound()
        window = GameWindow()
        if window.hwnd != hwnd:
            raise RuntimeError('game_window_changed')
        with np.load(ROOT / 'assets' / 'anchors.npz', allow_pickle=False) as anchors:
            templates = dict(anchors)
        with socket.socket() as listener:
            listener.bind(('127.0.0.1', 0))
            listener.listen()
            token = secrets.token_urlsafe(32)
            path = session_path(hwnd, pid)
            path.parent.mkdir(exist_ok=True)
            temporary = path.with_suffix('.tmp')
            temporary.write_text(json.dumps({'port': listener.getsockname()[1], 'token': token}), encoding='utf-8')
            temporary.replace(path)
            try:
                serve_input(listener, token.encode('ascii'), assert_bound, window, templates)
            finally:
                path.unlink(missing_ok=True)
    finally:
        win32api.CloseHandle(mutex)


def launch_from_desktop():
    try:
        hwnd, pid = game_identity()
    except RuntimeError:
        print('请先打开明日方舟并进入个人模拟。')
        return 1
    if InputSession().start()['status'] == 'ok':
        print('游戏输入程序已启动。')
        return 0
    args = subprocess.list2cmdline(['-X', 'utf8', str(Path(__file__).resolve()),
                                   '--worker', str(hwnd), str(pid)])
    print('请在 Windows 管理员确认中选择「是」，然后切回明日方舟。', flush=True)
    try:
        win32api.ShellExecute(0, 'runas', sys.executable, args, str(ROOT), 0)
    except win32api.error as error:
        print(f'Windows 未能启动游戏输入程序，错误代码 {error.winerror}。')
        return 1
    return 0


if __name__ == '__main__':
    if sys.argv[1:] == ['--launch-manual']:
        sys.exit(launch_from_desktop())
    if len(sys.argv) == 4 and sys.argv[1] == '--worker':
        try:
            worker(int(sys.argv[2]), int(sys.argv[3]))
        except (OSError, RuntimeError, ValueError):
            pass
