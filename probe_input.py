"""One-shot, non-spending probe for elevated PC input."""
import ctypes
import argparse
import json
import time
from pathlib import Path

import cv2

from recognition import Observer, SHOP_RECTS, HUD, adjusted, crop
from window import GameWindow

LOG = Path(__file__).resolve().parent / '.local' / 'elevated-input-probe.json'


def record(status, **details):
    LOG.parent.mkdir(exist_ok=True)
    tmp = LOG.with_suffix('.tmp')
    tmp.write_text(json.dumps({'status': status, **details}, ensure_ascii=False), encoding='utf-8')
    tmp.replace(LOG)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--buy-slot', type=int, choices=range(1, 5))
    parser.add_argument('--unit')
    parser.add_argument('--cost', type=int)
    args = parser.parse_args()
    buying = args.buy_slot is not None
    if buying and (not args.unit or args.cost is None):
        parser.error('a purchase requires an exact unit and cost')
    if not ctypes.windll.shell32.IsUserAnAdmin():
        record('not_elevated')
        return
    window = GameWindow()
    observer = Observer()
    record('waiting_for_game_foreground')
    deadline = time.monotonic() + 45
    while not window.status()['foreground']:
        if time.monotonic() >= deadline:
            record('foreground_timeout')
            return
        time.sleep(.25)
    frame = window.capture()
    before = observer.observe(frame)
    target = (1781, 986)
    if buying:
        x, y, x2, y2 = SHOP_RECTS[args.buy_slot - 1]
        if before['shop_open']:
            card = before['shop'][args.buy_slot - 1]
            if card['name'] != args.unit or card['cost'] != args.cost:
                record('purchase_precondition_failed', before=before)
                return
            h, w = frame.shape[:2]
            window.click((round(w * (x+x2)/3840), round(h * (y+y2)/2160)))
            time.sleep(.4)
            frame = window.capture()
        detail = adjusted(frame)
        name = observer.read(crop(detail, (21, 277, 156, 314)))
        label = observer.read(crop(detail, (x+45, 1000, x2-30, 1045)))
        cost = observer.number(crop(detail, (x+148, y+2, x+187, y+31)), 0, 20)
        funds = observer.number(crop(detail, HUD['funds']))
        if (name != [args.unit] or label != ['确认购买'] or cost != args.cost or
                funds is None or funds < cost or not observer.matches(detail, 'rest')):
            record('purchase_precondition_failed', before=before)
            return
        before['funds'] = funds
        before['round'] = observer.number(crop(detail, HUD['round']), 1, 9)
        target = ((x+x2)//2, 1021)
    elif before['phase'] != 'rest' or not before['shop_open']:
        record('expected_open_shop', before=before)
        return
    h, w = frame.shape[:2]
    window.click((round(w * target[0] / 1920), round(h * target[1] / 1080)))
    deadline = time.monotonic() + 2
    while time.monotonic() < deadline:
        time.sleep(.15)
        current = window.capture()
        after = observer.observe(current)
        if after['phase'] != 'rest' or after['round'] != before['round']:
            continue
        if buying:
            bench = (220, 665, 1440, 774)
            diff = cv2.absdiff(crop(adjusted(frame), bench), crop(adjusted(current), bench))
            bench_changed = bool((diff.max(axis=2) > 35).sum() > 250)
            if (after['shop_open'] and after['funds'] == before['funds'] - args.cost and
                    after['shop'][args.buy_slot - 1]['name'] != args.unit and bench_changed):
                cv2.imwrite(str(LOG.with_name('purchase-frame.png')), adjusted(current))
                record('purchase_verified', before=before, after=after, game=window.status())
                return
        elif not after['shop_open']:
            record('shop_closed', before=before, after=after, game=window.status())
            return
    if buying:
        cv2.imwrite(str(LOG.with_name('purchase-frame.png')), adjusted(current))
    record('effect_unconfirmed', before=before, after=after, game=window.status())


if __name__ == '__main__':
    try:
        main()
    except Exception as error:
        record('probe_error', error=str(error))
