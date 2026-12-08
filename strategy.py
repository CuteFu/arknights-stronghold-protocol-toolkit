"""Covenant intel and strategy selection for single-player setup."""
import re
import time
from functools import lru_cache

import cv2
import numpy as np

from recognition import adjusted, crop
from routes import assistant_data
from simulation import SPEED

# This mode omits these bonds even before a pool is selected.
MODE_EXCLUDED = {'阿戈尔', '卡西米尔', '奇迹', '投资人', '灵巧', '独行', '突袭', '绝技'}
NOTES = {
    '陈': '按防御与法抗选择较有利的物理或法术伤害，仍受对应抗性和阶段减伤影响。精锐额外获得攻击及攻速加成。',
    '华法琳': '多等阶阵容、早升店并激活盟约时收益更高。',
    '阿米娅': '评估能否同时激活至少三种盟约，单纯拥有干员不够。',
    '坎诺特': '跨轮存钱时有效，需衡量留钱与即时补强。',
    '贾维': '需单轮多次刷新，资金紧张时触发成本高。',
    '佩佩': '适合早升店并购买萨尔贡干员。',
    '休露丝': '需要每轮有值得购买的谢拉格干员。',
    '老鲤': '前两轮缺少购买资金，评估开局承压能力。',
}


def read_pools(frame, observer):
    bonds = {c['name']: c['bondType'] for c in assistant_data('covenants')['covenants']}

    def label(x, y, kind):
        words = observer.read(crop(frame, (x-64, y-18, x+64, y+18)))
        name = ''.join(''.join(words).split())
        return name if bonds.get(name) == kind else None

    if getattr(observer, 'simulation', SPEED) != SPEED:
        legacy = '确认本局信息' in ''.join(observer.read(frame[15:91, 550:884])) and not observer.matches(frame, 'opening_intel', .89)
        if legacy:
            expanded = observer.simulation.core
            xs = ((277, 411, 546), (855, 987, 1120)) if expanded else ((344, 476), (925, 1057))
            pools = {}
            for side, columns in zip(('left', 'right'), xs):
                names = [label(x, 425, 'SEASON') for x in columns]
                second = (344, 476) if side == 'left' else (925, 1057)
                pools[side] = names + [label(x, 607, 'SEASON') for x in second]
            extra = [label(174+116*i, 885, 'REGULAR') for i in range(10)]
            return {'pools': pools, 'secondary': extra if expanded else extra[:8],
                    'incomplete': [] if expanded else extra[8:], 'selected_pool': None,
                    'secondary_partial': expanded}
    pools = {}
    expanded = getattr(observer, 'simulation', SPEED).core
    for side, center in [('left', 350), ('right', 997)]:
        pair = (center-74, center+74) if side == 'left' else (922, 1072)
        top = (center-148, center, center+148) if expanded else pair
        pools[side] = [label(x, 472, 'SEASON') for x in top] + [label(x, 670, 'SEASON') for x in pair]
    extra = [label(88 + 129*i, 982, 'REGULAR') for i in range(10)]
    # The last two secondary bonds have incomplete rosters. Read their names
    # from the intel page and keep that distinction from a disabled core pool.
    brightness = [float(frame[699:706, x-60:x+60, 1].mean()) for x in (280, 920)]
    side = None
    if abs(brightness[0] - brightness[1]) > 55:
        side = 'left' if brightness[0] > brightness[1] else 'right'
    if expanded:
        return {'pools': pools, 'secondary': extra, 'incomplete': [], 'selected_pool': side,
                'secondary_partial': True}
    return {'pools': pools, 'secondary': extra[:8], 'incomplete': extra[8:], 'selected_pool': side}


def availability(intel, side, simulation=SPEED):
    pools = intel.get('pools', {})
    enabled = set(intel.get('secondary', []))
    disabled = set() if simulation.core else set(MODE_EXCLUDED)
    if side in ('left', 'right'):
        enabled.update(pools.get(side, []))
        disabled.update(pools.get('right' if side == 'left' else 'left', []))
    incomplete = set(intel.get('incomplete', []))
    conflicts = (enabled & disabled) | (enabled & incomplete) | {None}
    return {'secondary_partial': intel.get('secondary_partial', False), 'selected_pool': side, 'enabled': sorted(enabled - conflicts),
            'disabled': sorted(disabled - conflicts), 'incomplete': sorted(incomplete - conflicts),
            'unread': sum(v is None for values in [*pools.values(), intel.get('secondary', []),
                                                   intel.get('incomplete', [])] for v in values)}


def catalog(context=None, simulation=SPEED):
    context = context or availability({}, None, simulation)
    bonds = {b['name']: b['bondType'] for b in assistant_data('covenants')['covenants']}
    cards = []
    for entry in assistant_data('strategies')['strategies']:
        if simulation.id in entry['inactiveModes']:
            continue
        description = entry['description']
        related = sorted(set(re.findall(r'【([^】]+)】', description)) & bonds.keys())
        status = {name: next((key for key in ('disabled', 'incomplete', 'enabled')
                              if name in context.get(key, [])), 'unknown') for name in related}
        card = {k: entry[k] for k in ('id', 'name', 'initiator', 'description', 'initialHp', 'unlockRequirement')}
        card.update(cost_text=re.findall(r'[^，。；\n]*(?:消耗|花费)[^，。；\n]*', description) or None,
                    timing_text=re.findall(r'(?:每(?:个)?回合|每场战斗|每局|休整期(?:开始|结束)时|限一次)', description) or None,
                    slot=len(cards)+1, bonds=status, manual_activation=any(
            word in description for word in ('拖拽使用', '点击使用')), advice=NOTES.get(entry['initiator']))
        card['execution'] = ('passive' if not card['manual_activation'] else
                             'variable_cost_unverified' if '指令消耗资金' in description else
                             'field_target_calibrated' if entry['name'] == '幻画为真' else 'pending_live_verification')
        card['group'] = '盟约型' if any(bonds[k] == 'SEASON' for k in related) else '泛用型'
        card['suitability'] = ('restricted' if 'disabled' in status.values() else
                               'partial' if 'incomplete' in status.values() else
                               'unknown' if 'unknown' in status.values() else 'available')
        cards.append(card)
    return cards


def lookup(cards, key):
    return next((c for c in cards if key in (c['id'], c['name'], c['initiator'], c['slot'])), None)


def verified_card(cards, lines):
    def clean(s):
        return re.sub(r'[\s「」“”【】·:：。]', '', s).lower()
    text = {clean(line) for line in lines}
    hits = [c for c in cards if clean(c['initiator']) in text or clean(c['name']) in text]
    return hits[0] if len(hits) == 1 else None


def detail(frame, observer, cards):
    lines = observer.read(crop(frame, (1478, 550, 1890, 602)))
    match = verified_card(cards, lines)
    if not match:
        lines += observer.read(crop(frame, (1472, 631, 1898, 685)), detect=True)
        match = verified_card(cards, lines)
    return lines, match


def confirm_enabled(frame):
    # Sample the turquoise confirmation button, away from the card badges.
    b, g, r = cv2.split(frame[962:1024, 1490:1780].astype(np.int16))
    return bool(((g > 120) & (g-r > 45) & (b-r > 30)).mean() > .28)


def scroll_thumb(frame, selected):
    x = 1434 if selected else 1830
    strip = frame[157:1060, x-6:x+6]
    rows = (strip.min(axis=2) > 108).sum(axis=1) >= 4
    edges = np.flatnonzero(np.diff(np.r_[False, rows, False].astype(int)))
    spans = [(b-a, a) for a, b in zip(edges[::2], edges[1::2]) if b-a >= 60]
    if not spans:
        return None
    height, start = max(spans)
    return int(start), int(height)


@lru_cache(maxsize=1)
def portrait_features():
    y, x = np.ogrid[:32, :32]
    mask = (x-15.5)**2 + (y-15.5)**2 < 144
    refs = {}
    for key, data in assistant_data('strategy_portraits').items():
        v = np.asarray(data, np.float32)
        if len(v) == mask.sum():
            v = v - v.mean()
            refs[key] = v / max(float(np.linalg.norm(v)), 1e-6)
    return mask, refs


def card_centers(gray, first_x, top=166):
    # Find both horizontal borders. Each group may begin on a different row.
    for col in range(4):
        x = first_x + 210*col
        profile = gray[:, x-84:x+84].mean(axis=1)
        edge = np.minimum(profile[4:-190], profile[190:-4]) - (profile[:-194] + profile[194:]) / 2
        centers = []
        for index in np.argsort(edge)[::-1]:
            if edge[index] < 9:
                break
            y = int(index) + 97
            if y >= top+90 and all(abs(y-other) > 30 for other in centers):
                centers.append(y)
                yield x, y


def rank_portraits(gray, centers, target):
    mask, refs = portrait_features()
    ref = refs.get(target)
    if ref is None:
        return []
    ranked = []
    for x, y in centers:
        patches = []
        for width in (158, 170, 182, 194):
            for dy in (-6, 0, 6):
                for dx in (-5, 0, 5):
                    tile = cv2.getRectSubPix(gray, (width, width), (x+dx, y+dy))
                    patches.append(cv2.resize(tile, (32, 32), interpolation=cv2.INTER_AREA)[mask])
        patch = np.asarray(patches, np.float32)
        patch -= patch.mean(axis=1, keepdims=True)
        scores = (patch @ ref) / np.maximum(np.linalg.norm(patch, axis=1), 1e-6)
        ranked.append((round(float(scores.max()), 3), x, y))
    return sorted(ranked, reverse=True)


class StrategyPicker:
    """Navigate just the strategy list. The caller separately confirms a verified choice."""

    def __init__(self, window, session, observer, phase_reader):
        self.window = window
        self.session = session
        self.observer = observer
        self.phase_reader = phase_reader
        self.attempts = []

    def capture(self):
        frame = adjusted(self.window.capture())
        phase = self.phase_reader(frame, self.observer.templates, self.observer)
        if phase not in ('strategy', 'strategy_selected'):
            raise RuntimeError('opening_phase_changed')
        return frame, phase

    def move(self, phase, action, value, **kwargs):
        self.session.request({'op': 'opening', 'phase': phase, 'action': action, 'value': value, **kwargs})
        time.sleep(.32 if action == 'strategy_card' else .19)
        frame, phase = self.capture()
        for _ in range(4):
            prior = scroll_thumb(frame, phase == 'strategy_selected')
            time.sleep(.08)
            frame, phase = self.capture()
            if prior and prior == scroll_thumb(frame, phase == 'strategy_selected'):
                break
        return frame, phase

    def reset(self):
        frame, phase = self.capture()
        for _ in range(3):
            thumb = scroll_thumb(frame, phase == 'strategy_selected')
            if thumb and thumb[0] <= 16:
                return frame, phase
            frame, phase = self.move(phase, 'wheel', 12)
        thumb = scroll_thumb(frame, phase == 'strategy_selected')
        if thumb and thumb[0] > 16:
            frame, phase = self.move(phase, 'scroll_to', 0)
        return frame, phase

    def choose(self, target, cards, deadline):
        frame, phase = self.reset()
        tried = set()
        step = 3
        for page in range(max(8, len(cards)//4)):
            if time.monotonic() >= deadline:
                break
            selected = phase == 'strategy_selected'
            thumb = scroll_thumb(frame, selected)
            first = 680 if selected else 1076
            gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
            ranked = rank_portraits(gray, card_centers(gray, first), target['id'])
            # The initial grid is fixed in this layout. Off-screen entries are
            # located by their own portraits, independent of locked-card ordering.
            if page == 0 and target['slot'] <= 16 and thumb and thumb[0] <= 16:
                row, col = divmod(target['slot']-1, 4)
                ranked.insert(0, (1.0, first+210*col, 370+210*row))
            # Reserve the weaker matches for deeper pages, where the visible
            # order depends on account unlocks and some portraits are dimmed.
            minimum = .53 if page == 0 else .26
            for score, x, y in ranked[:4]:
                if score < minimum or time.monotonic() >= deadline:
                    break
                col = (x-first)//210
                key = (thumb[0]//10 if thumb else page, col, y//40)
                if key in tried:
                    continue
                tried.add(key)
                frame, phase = self.move(phase, 'strategy_card', y, column=col)
                actual, lines = None, []
                if phase == 'strategy_selected':
                    for _ in range(2):
                        lines, actual = detail(frame, self.observer, cards)
                        if actual and actual['id'] == target['id']:
                            break
                        time.sleep(.12)
                        frame, phase = self.capture()
                        if phase != 'strategy_selected':
                            actual = None
                            break
                self.attempts.append({'target': target['id'], 'page': page, 'column': col,
                                      'y': y, 'score': score, 'text': lines})
                if actual and actual['id'] == target['id']:
                    if confirm_enabled(frame):
                        return actual
                    self.attempts[-1]['reason'] = 'confirmation_unavailable'
                    return None
                # The list moves horizontally when opening details. If the
                # vertical position changed too, discard the old row coordinates.
                current = scroll_thumb(frame, phase == 'strategy_selected')
                if thumb and current and abs(thumb[0]-current[0]) > 8:
                    break
            if time.monotonic() >= deadline:
                break
            thumb = scroll_thumb(frame, phase == 'strategy_selected')
            if thumb and sum(thumb) >= 879:
                break
            frame, phase = self.move(phase, 'wheel', -step)
            after = scroll_thumb(frame, phase == 'strategy_selected')
            if not thumb or not after:
                continue
            delta = after[0] - thumb[0]
            desired = round(thumb[1] * .62)
            if delta < 5 or delta > thumb[1] * .78:
                # Correct stuck or oversized wheel steps using the thumb.
                dest = min(1000, round(1000*(thumb[0]-10+desired)/max(1, 885-thumb[1])))
                frame, phase = self.move(phase, 'scroll_to', max(0, dest))
            if delta > 0:
                step = max(1, min(10, round(step * desired / delta)))
        return None
