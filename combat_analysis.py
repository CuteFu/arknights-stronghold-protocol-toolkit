"""Local visual measurements and bounded, evidence-linked wave summaries."""
from datetime import datetime
from functools import lru_cache

import cv2
import numpy as np

from routes import assistant_data


@lru_cache(maxsize=2)
def projection(leader):
    refs = assistant_data('garrison_board_refs')
    grid, screen = zip(*refs['bossCameras' if leader else 'cameras']['collapsed'])
    target = np.float32(screen)
    if leader:
        target[:, 0] = 1 - target[:, 0]
    return cv2.getPerspectiveTransform(np.float32(grid), target)


def field_bars(frame, placements, tiles, leader):
    """Match the cyan operator bars to projected cells. Occlusion can hide a bar."""
    points = {}
    for p in placements:
        grid = p.get('grid') or tiles.get(p['tile'], {}).get('grid')
        if grid:
            points[p['tile']] = [grid[0]+.5-int(leader), grid[1]+1.29]
    if not points:
        return {}
    xy = cv2.perspectiveTransform(np.float32([list(points.values())]), projection(leader))[0]
    hsv = cv2.cvtColor(frame, cv2.COLOR_BGR2HSV)
    mask = cv2.inRange(hsv, (92, 75, 135), (108, 185, 255))
    mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, np.ones((2, 11), np.uint8))
    _, _, stats, _ = cv2.connectedComponentsWithStats(mask)
    assigned = {}
    for x, y, w, h, area in stats[1:]:
        if not 15 <= w <= 145 or not 2 <= h <= 12 or area < w*h*.65:
            continue
        # A damaged unit has a left-aligned, partially filled bar.
        distance = np.abs(x+59-xy[:, 0]*1920) + np.abs(y-xy[:, 1]*1080)
        i = int(distance.argmin())
        if distance[i] <= 57:
            tile = list(points)[i]
            assigned[tile] = max(assigned.get(tile, 0), int(w))
    return assigned


def wave_report(ledger, n):
    if not n or n < 1:
        return {}
    samples = [e for e in ledger.events if e['event']=='battle_sample' and e.get('round')==n]
    if not samples:
        return {}
    def seconds(e):
        return round((datetime.fromisoformat(e['at'])-datetime.fromisoformat(samples[0]['at'])).total_seconds(), 1)
    start = (ledger.latest('rest', n) or {}).get('health')
    end = (ledger.latest('rest', n+1) or {}).get('health')
    values = [s['health'] for s in samples if s.get('health') is not None]
    if end is None and values:
        end = values[-1]
    hp = [[seconds(s), s['boss_hp_fraction_estimate']] for s in samples
          if s.get('boss_hp_fraction_estimate') is not None]
    seen = {}
    for index, sample in enumerate(samples):
        for tile in sample.get('bars', {}):
            seen.setdefault(tile, []).append(index)
    missing = []
    for tile, indices in seen.items():
        later = [s for s in samples[indices[-1]+1:] if s.get('bars')]
        if len(indices)>=2 and len(later)>=3:
            missing.append(dict(tile=tile, unit=samples[0].get('units',{}).get(tile),
                                last_seen=seconds(samples[indices[-1]]), missing_since=seconds(later[0])))
    snapshot = ledger.latest('combat_start', n)
    if not snapshot:
        coverage = (ledger.latest('preflight',n) or {}).get('report',{}).get('coverage') or {}
        snapshot = dict(paths=coverage.get('variants',[]), unhealed=coverage.get('unhealed_tiles'))
    loss = start-end if None not in (start,end) and start>=end else None
    risks = []
    for v in snapshot.get('paths', []):
        for i, path in enumerate(v.get('air_paths', [])):
            if path['covered_cells'] < path['total_cells']:
                risks.append([v['level'],'air',i,path['total_cells']-path['covered_cells']])
        for i, path in enumerate(v.get('ground_paths', [])):
            if not path['blockers']:
                risks.append([v['level'],'ground',i,'unblocked'])
    last = next((s for s in reversed(samples) if s.get('kills') is not None), {})
    return dict(round=n, samples=len(samples), sampled_seconds=seconds(samples[-1]),
                health_loss=loss, end_from_next_rest=bool((ledger.latest('rest',n+1) or {}).get('health') is not None),
                counter=[last.get('kills'),last.get('total')], boss_hp_curve=hp,
                bars_seen={tile:len(indices) for tile,indices in seen.items()},
                possible_losses=sorted(missing,key=lambda item:item['missing_since']),
                route_risks=risks[:8], outside_healing=snapshot.get('unhealed'),
                evidence='秒数从首次战斗采样起算。血条消失可能受遮挡。路线缺口来自战前估计，漏怪类型和数量待核。')
