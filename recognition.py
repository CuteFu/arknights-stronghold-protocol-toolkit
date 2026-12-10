import re
import time
from pathlib import Path

import cv2
import numpy as np
from rapidocr import RapidOCR
from simulation import SPEED

ROOT = Path(__file__).resolve().parent
BASE_SIZE = (1920, 1080)
ANCHORS = {
    'opening_speed': (1510, 460, 1759, 531),
    'opening_difficulty': (1526, 37, 1807, 77),
    'opening_intel': (629, 27, 930, 75),
    'opening_strategy': (821, 35, 1074, 86),
    'opening_strategy_detail': (1489, 950, 1837, 1029),
    'opening_roster': (820, 31, 1156, 88),
    'mode': (166, 20, 329, 74),
    'mode_cyber_detail': (166, 20, 329, 74),
    'purchase_cyber': (1222, 990, 1318, 1020),
    'rest': (886, 30, 1052, 72),
    'shop': (1736, 966, 1834, 1007),
    'map': (1183, 155, 1344, 244),
    'map_left': (419, 218, 509, 452),
    'ready_modal': (846, 411, 1075, 463),
    'ready_summons': (278, 423, 568, 480),
    'ready_instruction': (493, 408, 1427, 526),
    'combat_cyber': (674, 1, 1165, 17),
    'combat_terminal': (840, 2, 1084, 21),
    'settlement_completed': (245, 288, 587, 386),
    'settlement_interrupted': (245, 288, 587, 386),
    'rest_cyber': (866, 20, 1048, 72),
    'shop_cyber': (1726, 985, 1831, 1026),
    'map_cyber': (850, 273, 965, 462),
    'upgrade_cyber_i': (508, 811, 652, 950),
    'shop_level_1': (550, 860, 610, 887),
    'shop_level_2': (306, 860, 366, 887),
    'shop_level_3': (306, 860, 366, 887),
    'shop_level_4': (306, 860, 366, 887),
}
SHOP_RECTS = [(678 + 244*i, 775, 908 + 244*i, 1066) for i in (0, 1, 2, 3, -1, -2)]
HUD = {'round': (698, 35, 752, 61), 'health': (1186, 34, 1235, 65),
       'funds': (1783, 777, 1830, 806), 'remaining': (1858, 573, 1918, 612),
       'upgrade_cost': (560, 778, 600, 806), 'refresh_cost': (1770, 638, 1810, 665)}


def is_w_label(name):
    # The animated rank marker can appear as a separate dot and numeral.
    return bool(name and re.fullmatch(r'[wW](?:\s*[.·。]?\s*[1IX])?', name))


def crop(frame, box):
    x1, y1, x2, y2 = box
    return frame[y1:y2, x1:x2]


def adjusted(frame):
    h, w = frame.shape[:2]
    if abs(w / h - 16/9) > .025:
        raise RuntimeError('unsupported_viewport_aspect_ratio')
    return cv2.resize(frame, BASE_SIZE, interpolation=cv2.INTER_AREA) if (w, h) != BASE_SIZE else frame


def template_matches(frame, key, template, threshold=.70):
    score = cv2.matchTemplate(crop(frame, ANCHORS[key]), template, cv2.TM_CCOEFF_NORMED)[0, 0]
    return bool(score >= threshold)


def label_matches(frame, label, reference, anchor, threshold):
    """Match just the static text, allowing small shifts from viewport resampling."""
    x1, y1, x2, y2 = label
    x, y, _, _ = ANCHORS[anchor]
    needle = reference[y1-y:y2-y, x1-x:x2-x]
    area = frame[y1-10:y2+10, x1-16:x2+16]
    score = cv2.matchTemplate(cv2.cvtColor(area, cv2.COLOR_BGR2GRAY),
                             cv2.cvtColor(needle, cv2.COLOR_BGR2GRAY), cv2.TM_CCOEFF_NORMED).max()
    return bool(score >= threshold)


def is_speed(frame, templates):
    x1, y1, x2, y2 = 220, 36, 319, 61
    x, y, _, _ = ANCHORS['mode']
    reference = templates['mode'][y1-y:y2-y, x1-x:x2-x]
    area = frame[y1-5:y2+5, x1-6:x2+6]

    reference_hsv = cv2.cvtColor(reference, cv2.COLOR_BGR2HSV)
    area_hsv = cv2.cvtColor(area, cv2.COLOR_BGR2HSV)
    label = cv2.inRange(reference_hsv, (3, 140, 140), (25, 255, 255))
    # The facing preview dims the mode label while preserving its shape.
    for brightness in (140, 95, 65):
        mask = cv2.inRange(area_hsv, (3, 140, brightness), (25, 255, 255))
        if cv2.matchTemplate(mask, label, cv2.TM_CCORR_NORMED).max() >= .83:
            return True
    return False


def rest_theme(frame, templates):
    for key in ('rest_cyber', 'rest'):
        if label_matches(frame, (943, 35, 1051, 63) if key == 'rest' else (943, 34, 1043, 64),
                         templates[key], key, .73):
            return 'cyber' if key == 'rest_cyber' else 'terminal'
    return None


class Observer:
    def __init__(self, simulation=SPEED):
        self.simulation = simulation
        self.templates = dict(np.load(ROOT / 'assets' / 'anchors.npz'))
        self.ocr = RapidOCR(params={'Global.use_cls': False,
                                    'EngineConfig.onnxruntime.intra_op_num_threads': 2,
                                    'EngineConfig.onnxruntime.inter_op_num_threads': 1})
        self.free_refresh = cv2.imread(str(ROOT / 'assets/free-refresh.png'))
        self.cache = {}
        self.calls = []

    def mode_matches(self, frame):
        if self.simulation == SPEED:
            return is_speed(frame, self.templates)
        if self.simulation.level >= 9:
            red_area = cv2.cvtColor(frame[24:71,151:379], cv2.COLOR_BGR2HSV)
            red = cv2.inRange(red_area,(0,135,112),(13,255,255)) | cv2.inRange(red_area,(170,135,112),(179,255,255))
            label = ''.join(self.read(cv2.cvtColor(red, cv2.COLOR_GRAY2BGR))).strip()
            if re.fullmatch(r'规程等级[0-9]+', label):
                return label == self.simulation.label
        for rect in ((194, 45, 377, 91), (151, 24, 379, 71), (155, 31, 375, 88), (120, 14, 396, 92)):
            label = ''.join(''.join(self.read(crop(frame, rect))).split())
            if re.fullmatch(r'规程等级[0-9]+', label):
                return label == self.simulation.label
        # Character portraits under an open purchase panel can obscure the level label.
        area = crop(frame, (151,24,358,71))
        orange = cv2.inRange(cv2.cvtColor(area, cv2.COLOR_BGR2HSV), (9,118,147), (31,255,255))
        label = ''.join(self.read(cv2.cvtColor(orange, cv2.COLOR_GRAY2BGR))).strip()
        return label == self.simulation.label

    def matches(self, frame, key, threshold=.70):
        return template_matches(frame, key, self.templates[key], threshold)

    def read(self, patch, detect=False):
        start = time.perf_counter()
        key = (patch.shape, patch.tobytes())
        if not detect and key in self.cache:
            self.calls.append({'shape': list(patch.shape[:2]), 'hit': True, 'ms': 0})
            return self.cache[key]
        patch = cv2.resize(patch, None, fx=2, fy=2, interpolation=cv2.INTER_CUBIC)
        result = self.ocr(patch, use_det=detect, use_cls=False, text_score=.67)
        self.calls.append({'shape': list(key[0][:2]), 'hit': False, 'detect': detect,
                           'ms': round((time.perf_counter()-start)*1000, 2)})
        words = list(result.txts or [])
        if not detect:
            if len(self.cache) >= 128:
                self.cache.clear()
            self.cache[key] = words
        return words

    def number(self, patch, lower=0, upper=999):
        words = self.read(patch)
        if len(words) != 1 or not re.fullmatch(r'[0-9]+', words[0]):
            return None
        value = int(words[0])
        return value if lower <= value <= upper else None

    def covenant_layers(self, raw, catalog, targets=None):
        frame = adjusted(raw)
        if not self.mode_matches(frame) or rest_theme(frame, self.templates) is None:
            return {}
        # The first blue arc locates the centered 120 px strip. The eighth icon
        # is clipped under W when the strip overflows. Only read complete labels.
        b, g, r = cv2.split(frame[94:147].astype(np.int16))
        hits = ((b-r > 45) & (b > 104) & (b-g > 18)).sum(axis=0) > 9
        edges = np.flatnonzero(np.diff(hits.astype(int)) == 1)
        for first in (570, *range(600, 961, 60)):
            centers = range(first, min(1921-first, 1390), 120)
            if not all(np.any(abs(edges-(x-39)) <= 4) for x in centers):
                continue
            labels = []
            for x in centers:
                name = ''.join(self.read(frame[172:200, x-56:x+56])).strip()
                if name in catalog:
                    labels.append((name, x, 185))
            if labels and len(labels) == len(centers):
                return self.layer_votes(frame, [v for v in labels if not targets or v[0] in targets])
        if targets:
            # Fast event reads avoid full text detection when icons move or overflow.
            labels = []
            for x in range(570, 1390, 30):
                if np.any(abs(edges-(x-39)) <= 4):
                    key = ''.join(self.read(frame[172:200,x-56:x+56])).strip()
                    if key in targets:
                        labels.append((key,x,185))
            return self.layer_votes(frame, labels)
        # Unknown theme, slide animation or a cropped label.

        labels = crop(frame, (420, 157, 1500, 205))
        reading = self.ocr(cv2.resize(labels, None, fx=2, fy=2), use_det=True,
                           use_cls=False, text_score=.78)
        layers = {}
        if reading.boxes is None:
            return layers
        centers = []
        for text, box in zip(reading.txts or [], reading.boxes):
            name = ''.join(text.split())
            if name in catalog:
                x, y = np.rint(np.asarray(box).mean(axis=0) / 2).astype(int)
                centers.append((name, 420 + x, 157 + y))
        return self.layer_votes(frame, centers)

    def layer_votes(self, frame, centers):
        layers = {}
        for name, center, baseline in centers:
            votes = []
            for width in (22, 28, 34):
                words = self.read(crop(frame, (center-width, baseline-36, center+width, baseline-13)))
                if len(words) == 1:
                    digits = words[0].replace('O', '0').replace('o', '0')
                    if re.fullmatch('[0-9]{1,4}', digits):
                        votes.append(int(digits))
                        if len(votes) == 2 and votes[0] == votes[1]:
                            break
            layers[name] = next((n for n in votes if votes.count(n) >= 2), None)
        return layers

    def shop_expanded(self, frame, theme=None):
        theme = theme or rest_theme(frame, self.templates)
        if theme == 'cyber':
            return self.matches(frame, 'shop_cyber') and self.read(frame[984:1023, 1727:1800]) != ['展开']
        return bool(theme and self.matches(frame, 'shop'))

    def replacement(self, frame):
        ref = getattr(self,'replace_cancel',None)
        if ref is None:
            ref = self.replace_cancel = cv2.imread(str(ROOT/'assets/replace-cancel.png'))
        if cv2.matchTemplate(frame[230:341,1790:1900],ref,cv2.TM_CCOEFF_NORMED).max()<.9:
            return None
        if '装备已满' not in ''.join(self.read(frame[300:385,1235:1695])):
            return None
        from planning import item_info
        incoming = self.detail_unit(frame)
        target = ''.join(self.read(frame[250:300,1235:1515]))
        names = [''.join(self.read(frame[454:518,x:x+225])) for x in (1244,1644)]
        labels = [''.join(self.read(frame[867:923,x:x+150])) for x in (1245,1645)]
        return dict(unit=target, incoming=incoming, data=item_info(incoming) if incoming else None,
                    replacement_buttons=labels,
                    worn=[dict(slot=i,name=name,data=item_info(name) if name else None)
                          for i,name in enumerate(names,1)])

    def supply(self, frame):
        if self.simulation == SPEED:
            return []
        header = ''.join(self.read(frame[40:126, 255:525]))
        if header not in ('道具补给', '战术决策', '悬赏决策', '机密商店'):
            return []
        from planning import equipment
        from routes import assistant_data
        effects = ({t['name']: t['desc'] for t in assistant_data('adapt_tactics')} if header == '战术决策'
                   else {k: v['effect'] for k, v in equipment().items()})
        cards = []
        for slot, x in enumerate((260, 772, 1286), 1):
            selected = bool(frame[699:753, x+20:x+71].mean() > 175 and
                        self.read(frame[693:765, x+155:x+335]) == ['确认选择'])
            y = 385 if selected else 417
            name = ''.join(self.read(frame[y:y+67, x+157:x+419])).strip()
            effect = effects.get(name)
            if header == '悬赏决策':
                # The same title can describe different enemies and durations. Read this card.
                text = ''
                for top in range(y+117, y+219, 34):
                    text += ''.join(self.read(frame[top:top+34, x+12:x+404]))
                    if '资金' in text:
                        break
                bounty = name.startswith('悬赏') or name.endswith(('·悬赏','·特训'))
                amount = re.search(r'(?:获得[0-9]+|不获得)资金', text)
                effect = text if bounty and '添加' in text and amount else None
            cards.append(dict(slot=slot, name=name, selected=selected, kind=header, effect=effect))
        return cards

    def observe(self, raw):
        self.calls.clear()
        start = time.perf_counter()
        frame = adjusted(raw)
        theme = rest_theme(frame, self.templates)
        mode = self.mode_matches(frame)
        cyber = theme == 'cyber'
        rest = mode and theme is not None
        shop = rest and self.shop_expanded(frame, theme)
        known_map = mode and self.matches(frame, 'map') and self.matches(frame, 'map_cyber' if cyber else 'map_left')
        phase = 'unknown'
        if rest:
            phase = 'rest'
        elif self.matches(frame, 'ready_modal') or self.matches(frame, 'ready_summons', .9) or self.matches(frame, 'ready_instruction', .90):
            phase = 'ready_confirmation'
        elif mode and any(key in self.templates and self.matches(frame, key, threshold)
                          for key, threshold in (('combat_cyber', .85), ('combat_terminal', .89))):
            phase = 'combat'
        elif not mode and 'settlement_completed' in self.templates and self.matches(frame, 'settlement_completed', .90):
            phase = 'settlement'
        elif not mode and 'settlement_interrupted' in self.templates and self.matches(frame, 'settlement_interrupted', .90):
            phase = 'settlement'
        state = {**self.simulation.info(), 'mode': self.simulation.mode if mode or phase == 'ready_confirmation' else None,
                 'phase': phase, 'shop_open': shop, 'theme': 'cyber' if cyber else None,
                 'map_id': 'desert-01' if known_map else None,
                 'round': None, 'health': None, 'funds': None, 'remaining': None, 'shop': []}
        if rest and not shop and (panel := self.replacement(frame)):
            state.update(phase='equipment_full', replacement=panel)
        if phase == 'unknown' and not mode:
            cards = self.supply(frame)
            if cards:
                state.update(phase='supply', supply=cards)
        if phase == 'settlement':
            completed = 'settlement_completed' in self.templates and self.matches(frame, 'settlement_completed', .90)
            rounds = (84, 448, 205, 568) if completed else (192, 448, 294, 568)
            count = self.number(crop(frame, rounds), 0, self.simulation.maximum)
            # Wait until the counter has reached a possible winning round.
            if completed and not self.simulation.is_leader(count):
                state.update(mode=self.simulation.mode, phase='settlement_animation', raw_rounds_cleared=count)
            else:
                state.update(mode=self.simulation.mode, outcome='completed' if completed else 'interrupted',
                             rounds_cleared=count)
        if mode:
            normal_combat = phase == 'combat' and self.matches(frame, 'combat_terminal', .89)
            state['round'] = self.round_number(frame, cyber or normal_combat)
            health_box = ((1230, 32, 1279, 65) if phase == 'combat' and
                          self.matches(frame, 'combat_cyber', .85) else HUD['health'])
            state['health'] = self.number(crop(frame, health_box), 0, 99)
        if shop:
            state['funds'] = self.number(crop(frame, HUD['funds']))
            if (state['funds'] is None and self.read(crop(frame, HUD['funds'])) == ['O']
                    and self.number(frame[777:806,1783:1834]) == 0
                    and self.number(frame[777:806,1787:1826]) == 0):
                state['funds'] = 0
            state['remaining'] = self.remaining(frame)
            free_score = cv2.matchTemplate(frame[625:675, 1705:1865], self.free_refresh, cv2.TM_CCOEFF_NORMED)
            state['free_refresh'] = bool(free_score.max() >= .88)
            state['refresh_cost'] = 0 if state['free_refresh'] else self.number(crop(frame, HUD['refresh_cost']), 0, 99)
            center = self.upgrade_center(frame, cyber)
            state['upgrade_center'] = center
            state['upgrade_cost'] = self.number(crop(frame, (center-20, 778, center+20, 806)), 0, 99) if center else None
            state['shop_level'] = self.level(frame, center, cyber)
            slot_count = {580: 4, 336: 5, 92: 6}.get(center, 4)
            for slot, (x, y, x2, y2) in enumerate(SHOP_RECTS[:slot_count], 1):
                badge = cv2.cvtColor(crop(frame, (x+142, y+1, x+189, y+35)), cv2.COLOR_BGR2HSV)
                gold = cv2.inRange(badge, (12, 121, 151), (42, 255, 255))
                if cv2.countNonZero(gold) / gold.size < .10:
                    state['shop'].append({'slot': slot, 'name': None, 'cost': None})
                    continue
                cost = self.number(crop(frame, (x+148, y+2, x+187, y+31)), 0, 20)
                if self.purchase_button(frame, slot, cyber):
                    state['phase'] = 'purchase_confirmation'
                    state['purchase'] = {'slot': slot, 'name': self.detail_unit(frame), 'cost': cost}
                    state['shop'].append({'slot': slot, 'name': None, 'cost': None})
                    continue
                names = self.read(crop(frame, (x + 47, 996, x2 - 7, 1031)))
                name = (names[0].strip().rstrip('：:·•.。 ').strip() or None) if len(names) == 1 else None
                if name and re.fullmatch(r'[夕タ][1I]?', name):
                    name = '夕'
                if is_w_label(name):
                    name = 'W'
                if name:
                    name = re.sub(r'(?<=[一-鿿])[:：]1$', '1', name)
                if name and re.fullmatch(r'[一-鿿]{2,}1', name):
                    from routes import assistant_data
                    try:
                        if name[:-1] in assistant_data('operator_profiles')['operators']:
                            name = name[:-1]
                    except (KeyError, OSError, ValueError):
                        pass
                if name in ('无法购买', '无法调度', '已售罄'):
                    name = None
                state['shop'].append({'slot': slot, 'name': name, 'cost': cost if name else None})
            state['free_recruit'] = sum(card['cost'] == 0 for card in state['shop']) >= 3
        if self.simulation != SPEED and rest and state['round'] is None:
            state.update(phase='unverified_hud', shop_open=False)
        state['recognition_ms'] = round((time.perf_counter() - start) * 1000)
        return state

    def round_number(self, frame, cyber=False):
        box = (732, 36, 766, 64) if cyber else HUD['round']
        if self.simulation != SPEED and cyber:
            box = (723, 34, 773, 65)
        patch = crop(frame, box)
        number = self.number(patch, 1, self.simulation.maximum)
        if self.simulation.core and number is None and ''.join(self.read(patch)) in ('??', '？？'):
            return 15
        return number

    def remaining(self, frame):
        counter = self.read(crop(frame, HUD['remaining']))
        if len(counter) == 1:
            match = re.fullmatch(r'[:：]?\s*([0-9]{1,2}|[OoＯ])', counter[0])
            if match:
                value = 0 if match[1] in ('O', 'o', 'Ｏ') else int(match[1])
                if value <= 9:
                    return value
        # A colon touching the counter can turn 0 into 10. Check the digit alone.
        for area in ((1875, 573, 1916, 605), (1869, 573, 1916, 604)):
            digit = self.number(crop(frame, area), 0, 9)
            if digit is not None:
                return digit
        return None

    def upgrade_center(self, frame, cyber=False):
        if cyber:
            reference = self.templates['upgrade_cyber_i'][22:44, 37:106]
            for center in (92, 336, 580):
                area = crop(frame, (center-43, 827, center+43, 861))
                if cv2.matchTemplate(area, reference, cv2.TM_CCOEFF_NORMED).max() >= .85:
                    return center
            return None
        for x in (92, 336, 580):
            if self.read(crop(frame, (x-55, 803, x+55, 833))) == ['LEVEL']:
                return x
        return None

    def level(self, frame, center, cyber=False):
        if center is None:
            return None
        if cyber:
            area = cv2.cvtColor(crop(frame, (center-38, 853, center+38, 902)), cv2.COLOR_BGR2GRAY)
            scores = []
            for level in range(1, 5):
                reference = self.templates.get(f'shop_level_{level}')
                if reference is not None:
                    gray = cv2.cvtColor(reference, cv2.COLOR_BGR2GRAY)
                    scores.append((cv2.matchTemplate(area, gray, cv2.TM_CCOEFF_NORMED).max(), level))
            scores.sort(reverse=True)
            if scores and scores[0][0] >= .84 and (len(scores) == 1 or scores[0][0] - scores[1][0] >= .08):
                return scores[0][1]
        words = self.read(crop(frame, (center-40, 858, center+40, 929)))
        numerals = {'I': 1, 'II': 2, 'III': 3, 'IV': 4, 'V': 5, 'VI': 6,
                    'Ⅰ': 1, 'Ⅱ': 2, 'Ⅲ': 3, 'Ⅳ': 4, 'Ⅴ': 5, 'Ⅵ': 6,
                    '1': 1, '2': 2, '3': 3, '4': 4, '5': 5, '6': 6}
        return numerals.get(words[0].upper()) if words else None

    def purchase_button(self, frame, slot, cyber):
        x, _, x2, _ = SHOP_RECTS[slot - 1]
        if cyber and 'purchase_cyber' in self.templates:
            area = crop(frame, (x+39, 981, x+182, 1035))
            ref = self.templates['purchase_cyber']
            if cv2.matchTemplate(area, ref, cv2.TM_CCOEFF_NORMED).max() >= .82:
                return True
        button = (x+47, 987, x2-7, 1031) if cyber else (x+45, 996, x2-7, 1045)
        return self.read(crop(frame, button)) == ['确认购买']

    def detail_unit(self, frame):
        names = self.read(crop(frame, (21, 277, 290, 314)))
        if len(names) != 1:
            return None
        name = names[0].strip().rstrip('：:·•.。 ').strip()
        name = re.sub(r'(?<=[\u3400-\u9fff]人)\s*[A-Z]{1,2}$', '', name)
        if '·' in name or name.endswith(('人','公')):
            from routes import assistant_data
            units = assistant_data('operator_profiles')['operators']
            short = name.split('·')[0] if '·' in name else name[:-1]
            if name not in units and short in units and self.read(crop(frame,(21,277,min(290,28+36*len(short)),314))) == [short]:
                if not name.endswith('公') or self.read(crop(frame,(21,277,min(290,20+36*len(short)),314))) == [short]:
                    return short
        if re.fullmatch(r'[夕タ][1I]?', name):
            return '夕'
        if is_w_label(name):
            return 'W'
        if re.fullmatch(r'[\u3400-\u9fff]', name):
            focused = self.read(crop(frame, (21, 277, 120, 314)))
            if len(focused) == 1 and re.fullmatch(r'[\u3400-\u9fff]', focused[0]):
                return focused[0]
        suffix = re.fullmatch(r'([\u3400-\u9fff]{2,})\s*[A-Z]{1,2}', name)
        return suffix[1] if suffix else name

    def detail_unit_matches(self, frame, expected):
        if self.detail_unit(frame) == expected:
            return True
        # The details panel can show a level numeral to the right of the name.
        right = min(290, 28 + 36 * len(expected))
        return self.read(crop(frame, (21, 277, right, 314))) == [expected]

    def purchase_confirmation(self, raw, slot):
        frame = adjusted(raw)
        x, y, _, _ = SHOP_RECTS[slot - 1]
        theme = rest_theme(frame, self.templates)
        cyber = theme == 'cyber'
        if theme is None or not self.purchase_button(frame, slot, cyber):
            return None
        return {'name': self.detail_unit(frame),
                'cost': self.number(crop(frame, (x+148, y+2, x+187, y+31)), 0, 20),
                'funds': self.number(crop(frame, HUD['funds'])),
                'round': self.round_number(frame, cyber)}

    def upgrade_confirmation(self, raw, center):
        frame = adjusted(raw)
        theme = rest_theme(frame, self.templates)
        if theme is None or self.read(crop(frame, (center-49, 971, center+53, 1000))) != ['确认升级']:
            return None
        return {'cost': self.number(crop(frame, (center-20, 778, center+20, 806))),
                'funds': self.number(crop(frame, HUD['funds'])),
                'round': self.round_number(frame, theme == 'cyber')}

    def enemies(self, raw):
        frame = adjusted(raw)
        theme = rest_theme(frame, self.templates)
        heading = self.enemy_panel(frame)
        if theme is None or heading is None:
            return {'status': 'enemy_panel_not_detected'}
        return {'status': 'observed', 'round': self.round_number(frame, theme == 'cyber'),
                'panel_kind': 'leader' if heading == '领袖' else 'bounty' if heading == '悬赏' else 'enemies',
                'lines': self.read(crop(frame, (1281, 171, 1749, 670)), detect=True)}

    def enemy_panel(self, frame):
        words = self.read(crop(frame, (1194, 121, 1276, 159)))
        return words[0] if words in (['敌人'], ['领袖'], ['悬赏']) else None

    def combat_telemetry(self, raw):
        frame = adjusted(raw)
        normal_combat = self.matches(frame, 'combat_terminal', .89)
        box = (962, 28, 1042, 64) if normal_combat else (734, 29, 826, 63)
        counter = ''.join(self.read(crop(frame, box)))
        count = re.fullmatch(r'(\d{1,3})\s*[/／]\s*(\d{1,3})', counter)
        bar = cv2.cvtColor(crop(frame, (899, 44, 1148, 51)), cv2.COLOR_BGR2HSV)
        red = cv2.inRange(bar, (0, 130, 130), (10, 255, 255)) | cv2.inRange(bar, (165, 130, 130), (179, 255, 255))
        columns = np.flatnonzero((red != 0).mean(axis=0) >= .5)
        # A red run attached to the left edge is the fill, not the frame decoration.
        hp = None
        if not normal_combat and columns.size >= 4 and columns[0] <= 4 and (np.diff(columns) <= 3).all():
            hp = round((columns[-1] + 1) / red.shape[1], 3)
        return {'kills': int(count[1]) if count else None, 'total': int(count[2]) if count else None,
                'boss_hp_fraction_estimate': hp}


if __name__ == '__main__':
    import json
    import sys

    if sys.argv[1] == 'make-anchors':
        frame = adjusted(cv2.imread(sys.argv[2]))
        assets = ROOT / 'assets'
        assets.mkdir(exist_ok=True)
        existing = dict(np.load(assets / 'anchors.npz')) if (assets / 'anchors.npz').exists() else {}
        keys = sys.argv[3:] or ['mode', 'rest', 'shop', 'map', 'map_left']
        existing.update({k: crop(frame, ANCHORS[k]) for k in keys})
        np.savez_compressed(assets / 'anchors.npz', **existing)
    else:
        observer = Observer()
        frame = cv2.imread(sys.argv[1])
        for _ in range(2):
            print(json.dumps(observer.observe(frame), ensure_ascii=False))
