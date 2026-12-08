"""Calibrated deployment points and placement preview checks."""
import json

import cv2

from recognition import ROOT, crop
from simulation import SPEED

CATALOG = json.loads((ROOT / 'assets/current.json').read_text(encoding='utf-8'))
TILES = {tile['id']: tile for tile in CATALOG['map']['tiles'] if 'drop_point' in tile}
FACINGS = {'east': (135, 0), 'south': (0, 130), 'west': (-135, 0), 'north': (0, -130)}
CANCEL_MARK = cv2.imread(str(ROOT / 'assets/deployment-cancel.png'))


def usable_tile(tile, number, simulation=SPEED):
    if simulation.is_leader(number):
        return bool(tile.get('boss_only') or tile.get('boss_drop_point'))
    return not tile.get('boss_only')


def bench_point(slot, boss_camera=False):
    # On the leader board the bench is shifted half a slot to the right.
    # Stay left of the shop controls at the rightmost slot.
    rightmost = 1441 if boss_camera else 1381
    return (min(1425, rightmost - 121 * (slot - 1)), 707)


def facing_points(tile, facing):
    x, y = TILES[tile]['orientation_center']
    dx, dy = FACINGS[facing]
    return (x, y), (x + dx, y + dy)


def has_preview(frame, tile):
    x, y = TILES[tile]['orientation_center']
    # The cancel label is on the diamond's upper-left edge. The right-hand
    # border must also contain a white diagonal belonging to this square.
    red = crop(frame, (x-266, y-235, x-105, y-114))
    if cv2.matchTemplate(red, CANCEL_MARK, cv2.TM_CCOEFF_NORMED).max() < .76:
        return False
    hsv = cv2.cvtColor(red, cv2.COLOR_BGR2HSV)
    mask = cv2.inRange(hsv, (0, 160, 95), (10, 255, 255)) | cv2.inRange(hsv, (174, 160, 95), (179, 255, 255))
    _, _, components, centers = cv2.connectedComponentsWithStats(mask)
    if not any(area >= 1800 and abs(cx - 70) <= 34 and abs(cy - 59) <= 28
               for (_, _, _, _, area), (cx, cy) in zip(components[1:], centers[1:])):
        return False
    border = crop(frame, (x+85, y-195, min(x+342, 1920), y+138))
    white = cv2.inRange(border, (223, 223, 223), (255, 255, 255))
    lines = cv2.HoughLinesP(white, 1, 0.0174533, 45, minLineLength=95, maxLineGap=8)
    return lines is not None and any(
        .4 < abs(y2-y1) / max(1, abs(x2-x1)) < 1.6 for x1, y1, x2, y2 in lines.reshape(-1, 4)
    )


def map_tiles(map_id, number, simulation=SPEED):
    """Reuse measured screen positions only where the current map supports the cell."""
    if map_id in ('desert-01', 'm01'):
        return TILES
    if not map_id or simulation == SPEED:
        return {}
    from routes import assistant_data
    field = next((m for m in assistant_data('garrison_maps')['maps'] if m['id'] == map_id), None)
    if not field:
        return {}
    terrain = assistant_data('garrison_board_refs')['bossTerrain'][map_id]
    result = {}
    for name, tile in TILES.items():
        col, row = tile['grid']
        kind = field['cells'][row][col+2]
        if kind not in ('G', 'H'):
            continue
        original = terrain['normal'][row+1][col+1]
        leader = terrain['left'][row+1][col+1]
        if original & 2:
            continue
        if simulation.is_leader(number) and (leader != original or leader & 2):
            continue
        result[name] = dict(tile, terrain='high' if kind == 'H' else 'ground', calibration='projected')
    return result
