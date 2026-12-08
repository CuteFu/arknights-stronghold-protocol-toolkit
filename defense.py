"""Estimate threat coverage in the route catalog's logical grid."""
import math
from typing import Literal

from pydantic import BaseModel

from deployment import usable_tile, map_tiles
from simulation import SPEED
from routes import boss_health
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


def estimate_coverage(catalog, map_id, number, boss_id, placements, candidates, simulation=SPEED, query=None):
    routes = round_routes(map_id, number, boss_id, simulation)
    if routes['status'] != 'catalog':
        return {'status': routes['status'], 'candidates': routes.get('candidates', [])}
    try:
        profiles = assistant_data('operator_profiles')
        maps = assistant_data('garrison_maps')
        field = next(entry for entry in maps['maps'] if entry['id'] == MAPS[map_id])
    except (OSError, ValueError, KeyError, StopIteration):
        return {'status': 'coverage_catalog_unavailable'}

    tiles = map_tiles(map_id, number, simulation)
    suggestions = {(col, row): kind for row, terrain in enumerate(field['cells'], maps['rows'][0])
                   for col, kind in enumerate(terrain, maps['columns'][0]) if kind in ('G', 'H')}
    suggestions.update({tuple(tile['grid']): 'H' if tile['terrain'] == 'high' else 'G'
                        for tile in tiles.values() if 'grid' in tile and
                        (not tile.get('boss_only') or simulation.is_leader(number))})
    terrain_changes = []
    if simulation.is_leader(number):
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
        suggestions.update({tuple(tile['grid']): 'H' if tile['terrain'] == 'high' else 'G'
                            for tile in tiles.values() if tile.get('boss_only')})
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
    paths = []
    all_ground = set()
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
        paths.append((variant['level'], set().union(*ground_paths), set().union(*air_paths), boss_cells))
        all_ground.update(*ground_paths)
        all_air.update(*air_paths)
        all_boss.update(boss_cells)
        walk_boss = set().union(*(route_cells(r) for r in variant['routes'] if r['boss'] and r['motion'] == 'walk'))
        boss_blockers = sorted(t for t in blockers if positions[t] in walk_boss)
        results.append({'level': variant['level'], 'boss_blockers_on_path': boss_blockers,
                        'support_at_block': {t: sorted(k for k, cells in damage.items() if positions[t] in cells)
                                             for t in boss_blockers},
                        'healed_boss_blockers': [t for t in boss_blockers if positions[t] in healing],
                        'air_paths': [
            {'covered_cells': len(path & airborne), 'total_cells': len(path)} for path in air_paths],
            'ground_paths': [{'total_cells': len(path),
                              'blockers': sorted(tile for tile in blockers if positions[tile] in path)}
                             for path in ground_paths],
            'boss_targets': sorted(tile for tile, cells in damage.items() if cells & boss_cells),
            'boss_route_or_hitbox_known': bool(boss_cells)})

    def reach(profile, area):
        if is_healer(profile):
            return {'heals': sorted(t for t, cell in positions.items() if cell in area)}
        return {'ground_cells': len(area & all_ground), 'air_cells': len(area & all_air) if hits_air(profile) else 0,
                'boss_cells': len(area & all_boss),
                'covers_blockers': sorted(t for t in blockers if positions[t] in area)}

    deployed = {p.tile: reach(profiles['operators'][p.unit], unit_ranges[p.tile])
                for p in placements if p.tile in unit_ranges}
    occupants = {tuple(p.grid or tiles.get(p.tile, {}).get('grid', [])): p for p in placements}
    by_grid = {tuple(t['grid']): t for t in tiles.values() if 'grid' in t and usable_tile(t, number, simulation)}
    counts = {}
    for name in sorted(set(candidates)):
        profile = profiles['operators'].get(name, {})
        terrain = 'G' if profile.get('position') == '近战' else 'H'
        counts[name] = 4 * sum(kind == terrain for kind in suggestions.values()) if profile else None
    if query:
        name = query['unit']
        profile = profiles['operators'].get(name, {})
        source = next((p for p in placements if p.tile == query.get('source_tile')), None)
        if query.get('source_tile') and (not source or source.unit != name):
            return dict(status='source_mismatch')
        range_key = 'eliteRange' if (source.elite if source else query.get('elite')) else 'normalRange'
        ranges = profile.get(range_key) or {}
        offsets = profiles['ranges'].get(ranges.get('base'))
        if not offsets or profile.get('position') not in ('近战', '远程'):
            return dict(status='missing_profile_or_range')
        rows = []
        for cell, kind in sorted(suggestions.items()):
            if kind != ('G' if profile['position'] == '近战' else 'H'):
                continue
            tile = by_grid.get(cell, {})
            key = tile.get('id', f'grid:{cell[0]},{cell[1]}')
            old = occupants.get(cell)
            if query.get('tile') and query['tile'] != key:
                continue
            for facing in FACINGS:
                if query.get('facing') and facing != query['facing']:
                    continue
                area = attack_cells(offsets, cell, facing)
                before = unit_ranges.get(source.tile if source else old.tile if old else None)
                variants = []
                for level, ground, air, boss in paths:
                    targets = ground | (air if hits_air(profile) else set()) | boss
                    variants.append(dict(level=level,
                        ground=len(area & ground) if not is_healer(profile) else None,
                        air=len(area & air) if hits_air(profile) else None,
                        boss=len(area & boss) if boss and not is_healer(profile) else None,
                        gained=sorted((area-before) & targets) if before is not None and not is_healer(profile) else None,
                        lost=sorted((before-area) & targets) if before is not None and not is_healer(profile) else None))
                healers = [p.tile for p in placements if p not in (source, old)
                           and is_healer(profiles['operators'].get(p.unit, {}))
                           and cell in unit_ranges.get(p.tile, set())]
                rows.append(dict(tile=key, grid=cell, facing=facing, occupied_by=old.unit if old else None,
                    calibration=tile.get('calibration','preview_required') if tile.get('drop_point') else 'geometry_only',
                    supported_target=bool(tile.get('drop_point')), variants=variants,
                    existing_healers=healers, before=deployed.get(source.tile if source else old.tile if old else None),
                    after=reach(profile, area), displaced_coverage=deployed.get(old.tile) if old and old != source else None,
                    blocker_removed=bool(old and old.tile in blockers and old != source)))
        return dict(status='estimated', unit=name, candidate_count=counts.get(name), returned=len(rows),
                    rows=rows, ranges=ranges, missing=['contact_duration','damage','conditional_skill_uptime'],
                    basis='几何估计，换位和替换需复核装备、临时层数、实际地形和部署预览')
    moves = []
    if simulation.is_leader(number):
        for placement in placements:
            profile = profiles['operators'].get(placement.unit, {})
            range_key = 'eliteRange' if placement.elite else 'normalRange'
            offsets = profiles['ranges'].get((profile.get(range_key) or {}).get('base'))
            if not offsets or placement.tile not in deployed or is_healer(profile):
                continue
            for tile in tiles.values():
                if ('drop_point' not in tile or not usable_tile(tile, number, simulation)
                        or tile['terrain'] != tiles.get(placement.tile, {}).get('terrain')
                        or tuple(tile['grid']) in positions.values()):
                    continue
                options = []
                for facing in FACINGS:
                    info = reach(profile, attack_cells(offsets, tile['grid'], facing))
                    if info['boss_cells'] > deployed[placement.tile].get('boss_cells', 0):
                        options.append(dict(op='move', tile=placement.tile, expected_unit=placement.unit,
                                            destination=tile['id'], facing=facing, after=info,
                                            before=deployed[placement.tile], healed=tuple(tile['grid']) in healing))
                if options:
                    moves.append(max(options, key=lambda opt: (opt['after']['boss_cells'], opt['after']['air_cells'])))
    suggestions_by_unit = {}
    swap_options = []
    occupied = {p.tile: p.unit for p in placements}
    for name in sorted(set(candidates)):
        profile = profiles['operators'].get(name, {})
        offsets = profiles['ranges'].get((profile.get('normalRange') or {}).get('base'))
        if not offsets:
            continue
        terrain = 'ground' if profile.get('position') == '近战' else 'high'
        ranked = []
        for tile in tiles.values():
            if ('drop_point' not in tile or tile['terrain'] != terrain
                    or not usable_tile(tile, number, simulation)):
                continue
            old = occupied.get(tile['id'])
            if old and (not simulation.is_leader(number) or old == name or is_healer(profile)):
                continue
            if not old and tuple(tile['grid']) in positions.values():
                continue
            for facing in FACINGS:
                area = attack_cells(offsets, tile['grid'], facing)
                info = reach(profile, area)
                if is_healer(profile):
                    score = len(info['heals']) + 2 * len(blockers.intersection(info['heals']))
                else:
                    score = (info['ground_cells'] + 2 * info['air_cells'] + 3 * info['boss_cells']
                             + 2 * len(info['covers_blockers']))
                if old:
                    if info.get('boss_cells'):
                        swap_options.append({'op': 'swap', 'expected_unit': name, 'expected_displaced_unit': old,
                                             'tile': tile['id'], 'facing': facing, 'score': score, **info})
                    continue
                ranked.append({'tile': tile['id'], 'facing': facing, 'score': score, **info})
        suggestions_by_unit[name] = sorted(ranked, key=lambda v: -v['score'])[:2]
    options = []
    boss_options = []
    boss_tiles = {tuple(tile['grid']): tile['id'] for tile in tiles.values() if tile.get('boss_only')}
    for name in sorted(set(candidates)):
        profile = profiles['operators'].get(name, {})
        offsets = profiles['ranges'].get((profile.get('normalRange') or {}).get('base'))
        if not offsets or is_healer(profile):
            continue
        best = None
        calibrated = None
        for (col, row), kind in suggestions.items():
            if (col, row) in positions.values() or kind != ('G' if profile.get('position') == '近战' else 'H'):
                continue
            for facing in FACINGS:
                area = attack_cells(offsets, (col, row), facing)
                air_gain = len(area & (all_air - airborne)) if hits_air(profile) else 0
                boss_gain = len(area & all_boss)
                score = 3 * boss_gain + air_gain
                if (simulation.is_leader(number) and boss_gain and (col, row) in boss_tiles
                        and (calibrated is None or score > calibrated['score'])):
                    calibrated = {'unit': name, 'tile': boss_tiles[col, row], 'facing': facing, 'score': score}
                if score and (best is None or score > best['score']):
                    best = {'unit': name, 'grid': [col, row], 'facing': facing, 'score': score,
                            'air_cells_added': air_gain, 'boss_cells_in_range': boss_gain,
                            'deployment_requires_live_verification': True}
        if best:
            options.append(best)
        if calibrated:
            boss_options.append(calibrated)
    return {'status': 'estimated', 'basis': 'base_ranges_and_catalog_paths', 'variants': results,
            'unknown_placements': uncertain, 'deployed_ranges': deployed,
            'candidate_count': counts, 'expand_with': 'placement_options', 'summary_limit_per_unit': 2,
            'deploy_options': suggestions_by_unit, 'boss_moves': moves,
            'boss_swap_options': sorted(swap_options, key=lambda v: -v['score']),
            'unhealed_tiles': sorted(tile for tile, cell in positions.items() if cell not in healing),
            'placement_candidates': sorted(options, key=lambda hint: -hint['score'])[:5],
            'calibrated_boss_candidates': sorted(boss_options, key=lambda hint: -hint['score']),
            'mode_id': simulation.id, 'boss_layout': simulation.is_leader(number), 'catalog_terrain_changes': terrain_changes,
            'camera_calibrated_for_boss': False}


def growth_plan(board, offers, reserves, layers, boss_id, coverage, strategy=None, elite_reserves=None,
                simulation=SPEED, number=None):
    profiles = assistant_data('operator_profiles')['operators']
    cards = {u['name']: u for u in assistant_data('operators')['operators']}
    required = {c['name']: c['activateCount'] for c in assistant_data('covenants')['covenants']}
    deployed = {p['unit'] for p in board}
    def bonds(name):
        card = cards.get(name, {})
        return set(card.get('coreCovenants', []) + card.get('additionalCovenants', []))
    counts = {key: sum(key in bonds(name) for name in deployed) for key in required}
    active = {key for key, count in counts.items() if count >= required[key]}
    growth = {}
    elite_reserves = elite_reserves or {}
    for name in sorted(set(offers) | set(reserves)):
        if name not in cards:
            continue
        copies = max(0, reserves.get(name, 0) - elite_reserves.get(name, 0)) + sum(p['unit'] == name and not p.get('elite') for p in board)
        growth[name] = {'copies': copies, 'merge_on_buy': copies == 2 and name in offers,
                        'can_merge_from_shop': 0 < copies < 3 and offers.count(name) >= 3 - copies,
                        'new_bonds_if_added': sorted(k for k in bonds(name) if name not in deployed
                                                    and counts.get(k, 0)+1 == required.get(k)),
                        'active_bonds': sorted(bonds(name) & active)}
    result = {'active_estimate': sorted(active), 'growth': growth}
    enemy = next((e for e in assistant_data('enemies') if e['id'] == boss_id), None)
    if not enemy or not enemy.get('hp') or not coverage.get('variants'):
        return result
    hp, armor, res = enemy['hp'], enemy.get('def') or 0, enemy.get('res') or 0
    hp = boss_health(boss_id, simulation, number) or hp
    strategy = (strategy or {}).get('initiator')
    def output(name, elite):
        profile = profiles.get(name, {})
        stats = profile.get('eliteStats' if elite else 'normalStats') or {}
        if is_healer(profile) or not stats.get('interval') or not stats.get('atk'):
            return 0
        buffs = active & bonds(name)
        bonus = {3: .2, 4: .3, 5: .4}.get(min(5, len(active)), 0) if strategy == '阿米娅' else 0
        for key, base, rate in [('精准', .10, .012), ('炎', .23, .009)]:
            if key in buffs:
                bonus += base + rate * (layers.get(key) or 0)
        chen = strategy == '陈'
        aspd = stats.get('aspd') or 100
        if chen and elite:
            bonus += .16
            aspd += 16
        atk = stats['atk'] * (1 + bonus)
        physical, magic = max(.05 * atk, atk - armor), atk * max(.05, 1 - res / 100)
        hit = magic if profile.get('profession') in ('术师', '辅助') else physical
        if chen:
            hit = max(physical, magic)
        if '奥术' in buffs:
            hit += magic * (.20 + .004 * (layers.get('奥术') or 0))
        return round(hit * aspd / (100 * stats['interval']) * (stats.get('skillFactor') or 1), 1)
    projections = []
    for variant in coverage['variants']:
        dps = {p['tile']: output(p['unit'], p.get('elite')) for p in board if p['tile'] in variant['boss_targets']}
        total = sum(dps.values())
        projections.append({'by_tile_dps': dps, 'continuous_seconds_needed': round(hp/total, 1) if total else None,
                            'damage_60s': round(total*60), 'damage_120s': round(total*120)})
    result.update(boss_hp=hp, armor=armor, resistance=res, projections=projections,
                  candidate_dps_if_in_range={n: output(n, bool(elite_reserves.get(n))) for n in growth},
                  basis='持续单目标估算，按职业推定伤害，含技能系数及部分盟约。未扣除转火、阵亡、移动、阶段减伤。')
    return result
