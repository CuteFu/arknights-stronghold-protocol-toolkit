"""Estimate threat coverage in the route catalog's logical grid."""
import math
from typing import Literal

from pydantic import BaseModel

from routes import MAPS, assistant_data, round_routes

FACINGS = ('east', 'south', 'west', 'north')
STATIC_HITBOX = {'enemy_9035_acspider': (4.95, 2.95, -1),
                 'enemy_9013_acstmk': (4.95, 2.95, -1)}


class Placement(BaseModel):
    unit: str
    tile: str
    facing: Literal['north', 'east', 'south', 'west']
    grid: tuple[int, int] | None = None
    elite: bool = False


def analyze(catalog, placements, enemies):
    tiles = {tile['id']: tile for tile in catalog['map']['tiles']}
    units = catalog['units']
    occupied = {p.tile for p in placements}
    if len(occupied) != len(placements) or any(p.tile not in tiles and p.grid is None for p in placements):
        raise ValueError('duplicate_or_unknown_tile')
    unknown = sorted({p.unit for p in placements if p.unit not in units})
    blockers = [p for p in placements if tiles.get(p.tile, {}).get('terrain') == 'ground'
                and (units.get(p.unit, {}).get('block') or 0) >= 2]
    healers = [p for p in placements if units.get(p.unit, {}).get('battle_role') == 'heal']
    alerts = []
    if not blockers:
        alerts.append({'type': 'no_ground_blocker', 'confidence': 'conditional' if unknown else 'high'})
    if not healers:
        alerts.append({'type': 'no_identified_healer', 'confidence': 'conditional' if unknown else 'high'})
    if '萨卡兹枯朽战士' in enemies:
        contacts = [p.tile for p in blockers if any(
            q.tile in tiles and abs(tiles[p.tile]['point'][0]-tiles[q.tile]['point'][0]) < 135 and
            abs(tiles[p.tile]['point'][1]-tiles[q.tile]['point'][1]) < 100
            for q in placements if q.tile != p.tile)]
        alerts.append({'type': 'death_area_damage', 'adjacent_blocker_tiles': contacts,
                       'note': '邻格是需要留意的区域，污染范围和实际击杀位置仍需看本波战斗。'})
    return {'basis': 'provided_placements', 'unknown_units': unknown,
            'blockers': [p.tile for p in blockers], 'healers': [p.tile for p in healers],
            'alerts': alerts, 'unverified': ['enemy_routes', 'attack_and_healing_coverage']}


def route_cells(route):
    cells = set()
    for segment in route['segments']:
        points = [(p['col'], p['row']) for p in segment]
        cells.update((math.floor(x), math.floor(y)) for x, y in points)
        for (x, y), (end_x, end_y) in zip(points, points[1:]):
            steps = max(1, math.ceil(4 * max(abs(end_x-x), abs(end_y-y))))
            for i in range(1, steps):
                cells.add((math.floor(x + (end_x-x)*i/steps), math.floor(y + (end_y-y)*i/steps)))
    return cells


def attack_cells(range_offsets, cell, facing):
    steps = FACINGS.index(facing)
    result = set()
    for x, y in range_offsets:
        for _ in range(steps):
            x, y = -y, x
        result.add((cell[0]+x, cell[1]+y))
    return result


def is_healer(profile):
    return profile.get('profession') == '医疗' or '奶位' in profile.get('roles', [])


def hits_air(profile):
    profession = profile.get('profession')
    branch = profile.get('subProfession')
    return profession == '术师' or (profession == '狙击' and branch != '投掷手') or branch == '领主'


def estimate_coverage(catalog, map_id, number, boss_id, placements, candidates):
    routes = round_routes(map_id, number, boss_id)
    if routes['status'] != 'catalog':
        return {'status': routes['status'], 'candidates': routes.get('candidates', [])}
    try:
        profiles = assistant_data('operator_profiles')
        maps = assistant_data('garrison_maps')
        field = next(entry for entry in maps['maps'] if entry['id'] == MAPS[map_id])
    except (OSError, ValueError, KeyError, StopIteration):
        return {'status': 'coverage_catalog_unavailable'}

    tiles = {tile['id']: tile for tile in catalog['map']['tiles']}
    suggestions = {(col, row): kind for row, terrain in enumerate(field['cells'], maps['rows'][0])
                   for col, kind in enumerate(terrain, maps['columns'][0]) if kind in ('G', 'H')}
    suggestions.update({tuple(tile['grid']): 'H' if tile['terrain'] == 'high' else 'G'
                        for tile in tiles.values() if 'grid' in tile and
                        (not tile.get('boss_only') or number == 9)})
    terrain_changes = []
    if number == 9:
        try:
            layouts = assistant_data('garrison_board_refs')['bossTerrain'][MAPS[map_id]]
            for row, (normal, boss) in enumerate(zip(layouts['normal'], layouts['left']), -1):
                for col, (before, after) in enumerate(zip(normal, boss), -1):
                    if before != after:
                        terrain_changes.append([col, row])
                    if after & 2 or before != after:
                        suggestions.pop((col, row), None)
        except (OSError, ValueError, KeyError):
            suggestions.clear()
        suggestions.update({tuple(tile['grid']): 'H' for tile in tiles.values() if tile.get('boss_only')})
    positions = {}
    unit_ranges = {}
    airborne = set()
    healing = set()
    blockers = set()
    uncertain = []
    for placement in placements:
        profile = profiles['operators'].get(placement.unit, {})
        grid = placement.grid or tiles.get(placement.tile, {}).get('grid')
        range_id = (profile.get('eliteRange' if placement.elite else 'normalRange') or {}).get('base')
        offsets = profiles['ranges'].get(range_id)
        if grid is None or not offsets:
            uncertain.append(placement.tile)
            continue
        positions[placement.tile] = tuple(grid)
        unit_ranges[placement.tile] = attack_cells(offsets, grid, placement.facing)
        if profile.get('position') == '近战' and (profile.get('blockCount') or 0) > 0:
            blockers.add(placement.tile)
        if is_healer(profile):
            healing.update(unit_ranges[placement.tile])
        elif hits_air(profile):
            airborne.update(unit_ranges[placement.tile])
    damage = {p.tile: unit_ranges[p.tile] for p in placements if p.tile in unit_ranges
              and not is_healer(profiles['operators'][p.unit])}
    results = []
    all_air = set()
    all_boss = set()
    for variant in routes['variants']:
        air_paths = [route_cells(r) for r in variant['routes'] if r['motion'] == 'fly' and not r['boss']]
        ground_paths = [route_cells(r) for r in variant['routes'] if r['motion'] == 'walk' and not r['boss']]
        boss_cells = set().union(*(route_cells(r) for r in variant['routes'] if r['boss']))
        for spot in variant['bossSpots']:
            x, y = spot['col'], spot['row']
            if boss_id in STATIC_HITBOX:
                width, height, offset = STATIC_HITBOX[boss_id]
                boss_cells.update((col, row)
                                  for col in range(math.floor(x-width/2), math.ceil(x+width/2))
                                  for row in range(math.floor(y+offset-height/2), math.ceil(y+offset+height/2)))
            else:
                boss_cells.add((math.floor(x), math.floor(y)))
        all_air.update(*air_paths)
        all_boss.update(boss_cells)
        results.append({'level': variant['level'], 'air_paths': [
            {'covered_cells': len(path & airborne), 'total_cells': len(path)} for path in air_paths],
            'ground_paths': [{'total_cells': len(path),
                              'blockers': sorted(tile for tile in blockers if positions[tile] in path)}
                             for path in ground_paths],
            'boss_targets': sorted(tile for tile, cells in damage.items() if cells & boss_cells),
            'boss_route_or_hitbox_known': bool(boss_cells)})

    options = []
    for name in sorted(set(candidates)):
        profile = profiles['operators'].get(name, {})
        offsets = profiles['ranges'].get((profile.get('normalRange') or {}).get('base'))
        if not offsets or is_healer(profile):
            continue
        best = None
        for (col, row), kind in suggestions.items():
            if (col, row) in positions.values() or kind != ('G' if profile.get('position') == '近战' else 'H'):
                continue
            for facing in FACINGS:
                area = attack_cells(offsets, (col, row), facing)
                air_gain = len(area & (all_air - airborne)) if hits_air(profile) else 0
                boss_gain = len(area & all_boss)
                score = 3 * boss_gain + air_gain
                if score and (best is None or score > best['score']):
                    best = {'unit': name, 'grid': [col, row], 'facing': facing, 'score': score,
                            'air_cells_added': air_gain, 'boss_cells_in_range': boss_gain,
                            'deployment_requires_live_verification': True}
        if best:
            options.append(best)
    return {'status': 'estimated', 'basis': 'base_ranges_and_catalog_paths', 'variants': results,
            'unknown_placements': uncertain,
            'unhealed_tiles': sorted(tile for tile, cell in positions.items() if cell not in healing),
            'placement_candidates': sorted(options, key=lambda hint: -hint['score'])[:5],
            'boss_layout': number == 9, 'catalog_terrain_changes': terrain_changes,
            'camera_calibrated_for_boss': False}
