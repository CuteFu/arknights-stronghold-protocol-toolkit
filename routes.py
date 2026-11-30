"""Read season route paths from the local StrongholdAssistant checkout."""
import json
from functools import lru_cache

from recognition import ROOT

ROUTE_SOURCE = ROOT.parent / 'StrongholdAssistant' / 'data' / 'garrison_routes.json'
MODE = 'mode_single_funny'
MAPS = {'desert-01': 'm01'}


@lru_cache(maxsize=1)
def route_data():
    return assistant_data('garrison_routes')


@lru_cache(maxsize=8)
def assistant_data(name):
    return json.loads((ROUTE_SOURCE.parent / f'{name}.json').read_text(encoding='utf-8-sig'))


def boss_details(value):
    if not value:
        return None
    value = value.strip().replace('冑', '胄')
    try:
        enemy_id = route_data()['bossIds'].get(value, value)
        bosses = assistant_data('bosses')['bosses']
    except (OSError, ValueError, KeyError):
        return None
    for boss in bosses:
        names = (boss['name'], *boss.get('aliases', []))
        if enemy_id == boss['enemyId'] or any(value.strip('“”「」') == name.strip('“”「」') for name in names):
            return {'id': boss['enemyId'], 'name': boss['name'], 'abilities': boss.get('abilityList', [])}
    return None


def enemies_from_lines(lines):
    try:
        enemies = assistant_data('enemies')
        bosses = assistant_data('bosses')['bosses']
    except (OSError, ValueError, KeyError):
        return [], None
    joined = '\n'.join(lines)
    found = []
    exact = {line.strip().strip('“”「」') for line in lines}
    for enemy in sorted(enemies, key=lambda entry: -len(entry['name'])):
        name = enemy['name']
        if name and (name.strip('“”「」') in exact or
                     (name in joined and not any(name in entry['name'] for entry in found))):
            found.append({'id': enemy['id'], 'name': name, 'motion': enemy.get('motion')})
    boss_text = ''.join(joined.split()).replace(':', '：').replace('冑', '胄')
    matches = [entry for entry in bosses if entry['name'].strip('“”「」') in boss_text]
    return found, boss_details(matches[0]['enemyId']) if len(matches) == 1 else None


def round_routes(map_id, round_number, boss_id=None):
    if map_id not in MAPS or round_number not in range(1, 10):
        return {'status': 'unsupported_map_or_round'}
    try:
        data = route_data()
        entries = data['battles'][MODE][str(round_number)]
        levels = data['maps'][MAPS[map_id]]['levels']
    except (OSError, KeyError, ValueError):
        return {'status': 'route_data_unavailable'}
    boss_round = any(entry.get('bossId') for entry in entries)
    if boss_round and boss_id is None:
        return {'status': 'boss_needed_or_unknown', 'round': round_number,
                'candidates': [{'boss_id': data['bossIds'].get(e['bossId'], e['bossId']),
                                'has_air_route': any(route['motion'] == 'fly' for route in
                                                     levels.get(e['level'], {}).get('routes', []))}
                               for e in entries]}
    variants = []
    for entry in entries:
        boss_key = entry.get('bossId')
        enemy_id = data.get('bossIds', {}).get(boss_key)
        if entry['level'] in levels and (not boss_round or boss_id in (boss_key, enemy_id)):
            variants.append({'level': entry['level'], 'boss_id': enemy_id, **levels[entry['level']]})
    if boss_round and not variants:
        return {'status': 'boss_needed_or_unknown', 'round': round_number}
    return {'status': 'catalog' if variants else 'route_data_unavailable', 'map_id': map_id,
            'round': round_number, 'mode': MODE, 'source': str(ROUTE_SOURCE),
            'coordinates': 'source_grid_col_row', 'variants': variants}
