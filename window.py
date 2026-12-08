import ctypes
import time

import cv2
import win32api
import win32gui
import win32process
import win32security
from maa.controller import Win32Controller
from maa.define import MaaWin32InputMethodEnum as Input, MaaWin32ScreencapMethodEnum as Capture


class GameWindow:
    def __init__(self, mouse='Seize', capture='ScreenDC'):
        ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
        self.mouse = Input[mouse]
        self.capture_method = Capture[capture]
        self.bind()

    def bind(self):
        self.hwnd = win32gui.FindWindow(None, '明日方舟')
        if not self.hwnd:
            raise RuntimeError('game_window_missing')
        self.controller = Win32Controller(self.hwnd, self.capture_method, self.mouse, self.mouse)
        self.check(self.controller.post_connection())
        self.controller.set_screenshot_use_raw_size(True)

    @staticmethod
    def check(job):
        job.wait()
        if not job.succeeded:
            raise RuntimeError('controller_action_failed')
        return job

    def capture(self):
        if not win32gui.IsWindow(self.hwnd):
            self.bind()
        if win32gui.IsIconic(self.hwnd):
            raise RuntimeError('game_window_unavailable')
        if self.capture_method == Capture.ScreenDC:
            self.check_foreground()
        image = self.check(self.controller.post_screencap()).get()
        if self.capture_method == Capture.ScreenDC:
            self.check_foreground()
        if image is None or image.size == 0 or image.std() < 3:
            raise RuntimeError('capture_empty')
        return image

    def check_foreground(self):
        if win32gui.GetForegroundWindow() != self.hwnd:
            raise RuntimeError('foreground_not_game')

    def status(self):
        _, pid = win32process.GetWindowThreadProcessId(self.hwnd)
        try:
            process = win32api.OpenProcess(0x1000, False, pid)
            token = win32security.OpenProcessToken(process, 8)
            elevated = bool(win32security.GetTokenInformation(token, win32security.TokenElevation))
            token_error = None
        except win32api.error as error:
            elevated, token_error = None, error.winerror
        return {'pid': pid, 'foreground': win32gui.GetForegroundWindow() == self.hwnd,
                'game_elevated': elevated, 'token_query_error': token_error}

    def press(self, key):
        self.check_foreground()
        self.check(self.controller.post_press_key(ord(key)))

    def click(self, point):
        self.check_foreground()
        self.check(self.controller.post_click(*point))

    def wheel(self, point, steps):
        self.check_foreground()
        win32api.SetCursorPos(win32gui.ClientToScreen(self.hwnd, point))
        self.check_foreground()
        self.check(self.controller.post_scroll(0, 120 * steps))

    def drag(self, src, dst, duration=500):
        self.check_foreground()
        self.check(self.controller.post_swipe(*src, *dst, duration))


if __name__ == '__main__':
    import argparse
    from pathlib import Path

    parser = argparse.ArgumentParser()
    parser.add_argument('--mouse', default='Seize')
    parser.add_argument('--capture', default='FramePool')
    parser.add_argument('--toggle', action='store_true')
    args = parser.parse_args()
    window = GameWindow(args.mouse, args.capture)
    start = time.monotonic()
    frame = window.capture()
    print(frame.shape, round((time.monotonic() - start) * 1000), 'ms', flush=True)
    Path('.local').mkdir(exist_ok=True)
    cv2.imwrite('.local/probe.png', frame)
    if args.toggle:
        h, w = frame.shape[:2]
        window.click((round(w * .931), round(h * .91)))
        time.sleep(.45)
        cv2.imwrite('.local/probe-after.png', window.capture())
