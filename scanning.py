"""Local sprite inference for the expanded shop camera. No input is sent."""
import json
import time
from functools import lru_cache

import cv2
import numpy as np
import onnxruntime as ort

from deployment import TILES, map_tiles, usable_tile
from recognition import ROOT, adjusted
from routes import DATA, SEASON
from simulation import SPEED


@lru_cache(maxsize=1)
def sprite_model():
    for root in (DATA, ROOT.parent / 'StrongholdAssistant' / 'data'):
        model = root / 'sprite-model.onnx'
        if model.is_file():
            config = ort.SessionOptions()
            config.intra_op_num_threads = 2
            try:
                weights = model.read_bytes()
            except PermissionError:
                cache = ROOT / '.local' / 'model-cache' / SEASON['assistant_revision'] / model.name
                if root != DATA or not cache.is_file():
                    raise RuntimeError('sprite_model_unreadable_run_sync_season')
                weights = cache.read_bytes()
            session = ort.InferenceSession(weights, config, providers=['CPUExecutionProvider'])
            names = json.loads((root / 'sprite-model-classes.json').read_text(encoding='utf-8-sig'))
            return session, names
    raise RuntimeError('sprite_model_missing')


def centers(zone, number, simulation=SPEED):
    if zone == 'bench':
        for slot in range(1, 11):
            yield slot, (1445 if simulation.is_leader(number) else 1384) - 121*(slot-1), 745, 150
    else:
        for name, tile in TILES.items():
            if usable_tile(tile, number, simulation) or simulation.is_leader(number) and not tile.get('boss_only'):
                x, y = tile.get('boss_point', tile['point']) if simulation.is_leader(number) else tile['point']
                if simulation.is_leader(number) and 'boss_point' not in tile and not tile.get('boss_only'):
                    x += 52
                yield name, x, y+38, 160


def facing_arrow(frame, x, y):
    # A visible orange chevron lies on the edge of the tile. The back arrow
    # is often hidden by the operator. Keep ambiguous directions unknown.
    patch = cv2.getRectSubPix(frame, (120, 100), (x, y-35))
    mask = cv2.inRange(cv2.cvtColor(patch, cv2.COLOR_BGR2HSV), (12, 221, 171), (23, 255, 255))
    sections = {'east': mask[26:74, 86:117], 'west': mask[26:74, 3:34],
                'south': mask[75:98, 32:88], 'north': mask[2:25, 32:88]}
    scores = sorted(((cv2.countNonZero(region), direction) for direction, region in sections.items()), reverse=True)
    if scores[0][0] >= 60 and scores[0][0] >= 3*scores[1][0]:
        return scores[0][1]
    return None


def retreat_button(frame):
    icon = cv2.imread(str(ROOT / 'assets/retreat-button.png'))
    return cv2.minMaxLoc(cv2.matchTemplate(frame[100:810, 300:1620], icon, cv2.TM_CCOEFF_NORMED))[1] > .87


class Scanner:
    def __init__(self, simulation=SPEED):
        self.simulation = simulation
        self.map_id = None
        self.cache = {}
        self.field_samples = {}
        with np.load(ROOT / 'assets/season-sprites.npz') as extra:
            self.supplements = {}
            for name, template in extra.items():
                if name == '镜匠':
                    template = template[28:66, 8:53]
                self.supplements[name] = [cv2.resize(template, None, fx=s, fy=s) for s in (1, 1.04)]
        self.rank = cv2.imread(str(ROOT / 'assets/rank-frame.png'), 0)

    def remember_field(self, frame, number, tile, unit):
        center = next(((x, y) for name, x, y, _ in centers('board', number, self.simulation) if name == tile), None)
        if center is None:
            return
        x, y = center
        # The face sits below the covenant strip and above the neighboring row.
        portrait = cv2.getRectSubPix(adjusted(frame), (56, 50), (x, y-91))
        self.field_samples[tile] = (unit, portrait)
        self.cache.pop((number, 'board', tile), None)

    def scan(self, frame, number, zone, force=False):
        started = time.perf_counter()
        frame = adjusted(frame)
        rows = []
        hits = 0
        tiles = map_tiles(self.map_id, number, self.simulation) if self.simulation != SPEED and zone == 'board' else TILES
        for key, x, y, offset in centers(zone, number, self.simulation):
            if zone == 'board' and key not in tiles:
                continue
            patch = cv2.getRectSubPix(frame, (180, 204), (x, y-78))
            gray = cv2.cvtColor(patch, cv2.COLOR_BGR2GRAY)
            thumb = cv2.resize(gray, (32, 36), interpolation=cv2.INTER_AREA)
            cache_key = (number, zone, key)
            prev = self.cache.get(cache_key)
            if not force and prev and np.max(cv2.absdiff(thumb, prev[0])) < 12:
                hits += 1
                rows.append(prev[1].copy())
                continue
            badge = cv2.cvtColor(cv2.getRectSubPix(frame, (84, 74), (x-42, y-offset)), cv2.COLOR_BGR2GRAY)
            rank_score = cv2.minMaxLoc(cv2.matchTemplate(badge, self.rank, cv2.TM_CCOEFF_NORMED))[1]
            model, names = sprite_model()
            tensor = cv2.dnn.blobFromImage(patch, 1/255, (160, 192), swapRB=True)
            logits = model.run(None, {model.get_inputs()[0].name: tensor})[0][0]
            top = int(logits.argmax())
            prob = float(1 / np.exp(logits - logits[top]).sum())
            # The top row is behind the covenant bar. Require agreement at two heights.
            covered = zone == 'board' and y < 335
            certain = prob >= .90 and rank_score > .50
            if covered or (rank_score > .5 and not certain):
                offset_y = -32 if zone == 'bench' else -20 if covered else 16
                shifted = cv2.getRectSubPix(frame, (180, 204), (x, y-78 + offset_y))
                blob = cv2.dnn.blobFromImage(shifted, 1/255, (160, 192), swapRB=True)
                other = model.run(None, {model.get_inputs()[0].name: blob})[0][0]
                score = float(1 / np.exp(other-other.max()).sum())
                if int(other.argmax()) == top and prob >= .45 and score >= .94 and (not covered or prob >= .94):
                    certain = True
                    prob = min(prob, score)
                elif covered and not certain and score > .85:
                    upper = cv2.getRectSubPix(frame, (165, 176), (x, y-96))
                    sample = cv2.dnn.blobFromImage(upper, 1/255, (160, 192), swapRB=True)
                    verify = model.run(None, {model.get_inputs()[0].name: sample})[0][0]
                    confidence = float(1 / np.exp(verify-verify.max()).sum())
                    if int(verify.argmax()) == int(other.argmax()) and confidence >= .9:
                        top, prob, certain = int(verify.argmax()), min(confidence, score), True
            unit = names[top] if certain else None
            if not certain and rank_score >= .5:
                # Three current-season sprites have no class in the pinned ONNX model.
                face = patch[40:156, 24:156]
                for extra, templates in self.supplements.items():
                    confidence = max(cv2.minMaxLoc(cv2.matchTemplate(face, t, cv2.TM_CCOEFF_NORMED))[1]
                                     for t in templates)
                    if confidence >= .81:
                        unit, prob, certain = extra, confidence, True
                        break
            source = 'season_template' if unit in self.supplements else 'sprite_model'
            if zone == 'board' and key in self.field_samples and not certain:
                known, portrait = self.field_samples[key]
                region = patch[44:130, 41:139]
                agreement = cv2.minMaxLoc(cv2.matchTemplate(region, portrait, cv2.TM_CCOEFF_NORMED))[1]
                if agreement >= .86:
                    unit, prob, certain, source = known, agreement, True, 'verified_deployment_template'
            row = {'slot' if zone == 'bench' else 'tile': key,
                   'unit': unit,
                   'occupancy': 'unit' if certain else 'unknown' if rank_score > .51 else 'empty',
                   'confidence': round(prob, 4), 'badge': round(rank_score, 3),
                   'source': source, 'elite': None, 'equipment': None, 'facing': None}
            if zone == 'board' and certain:
                row['facing'] = facing_arrow(frame, x, y)
            self.cache[cache_key] = (thumb, row.copy())
            rows.append(row)
        return {'entries': rows, 'cache_hits': hits, 'ms': round((time.perf_counter()-started)*1000, 2)}
