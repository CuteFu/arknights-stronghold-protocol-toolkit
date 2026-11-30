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
from pathlib import Path

import win32api
import win32event
import win32gui
import win32process
import winerror

from recognition import SHOP_RECTS, adjusted, is_speed, rest_theme, template_matches
from deployment import FACINGS, TILES, facing_points, has_preview
from opening import opening_phase, opening_point
from window import GameWindow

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
        self.guard = threading.RLock()

    def exchange(self, message):
        if self.identity is None:
            raise RuntimeError('input_session_required')
        try:
            endpoint = json.loads(session_path(*self.identity).read_text(encoding='utf-8'))
            with socket.create_connection(('127.0.0.1', endpoint['port']), timeout=5) as sock:
                channel = Channel(sock)
                try:
                    channel.send({**message, 'token': endpoint['token']})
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


def run_input(message, assert_bound, window, templates):
    op = message.get('op')
    try:
        if op != 'ping':
            window.check_foreground()
            frame = window.capture()
            normalized = adjusted(frame)
            if op == 'opening':
                phase = opening_phase(normalized, templates)
                if phase is None or phase != message.get('phase'):
                    raise RuntimeError('opening_phase_changed')
                point = opening_point(phase, message.get('action'), message.get('slot'))
                assert_bound()
                h, w = frame.shape[:2]
                window.click((round(point[0]*w/1920), round(point[1]*h/1080)))
                return {'status': 'ok', 'worker_pid': os.getpid()}
            if op == 'confirm_ready':
                if not template_matches(normalized, 'ready_modal', templates['ready_modal'], .90):
                    raise RuntimeError('ready_confirmation_not_detected')
            elif not is_speed(normalized, templates) or rest_theme(normalized, templates) is None:
                raise RuntimeError('input_requires_rest_phase')
            assert_bound()
            h, w = frame.shape[:2]
            if op in ('click', 'drag', 'face') and message.get('size') != [w, h]:
                raise RuntimeError('game_viewport_changed')

            def scale(point):
                x, y = point
                return round(x*w/1920), round(y*h/1080)

            if op == 'click' and (tuple(message.get('point', [])) in POINTS or
                                  playfield_point(message.get('point'))):
                window.click(scale(message['point']))
            elif op == 'drag' and all(playfield_point(message.get(k)) for k in ('from', 'to')):
                window.drag(scale(message['from']), scale(message['to']))
            elif op == 'face' and message.get('tile') in TILES and message.get('facing') in FACINGS:
                if not has_preview(normalized, message['tile']):
                    raise RuntimeError('deployment_preview_not_detected')
                source, target = facing_points(message['tile'], message['facing'])
                window.drag(scale(source), scale(target))
            elif op == 'open_shop':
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
        print('请先打开明日方舟并进入极速模拟。')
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
