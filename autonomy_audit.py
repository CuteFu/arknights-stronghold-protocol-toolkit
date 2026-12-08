"""Offline coverage inventory. No game window or API calls."""
import argparse
from collections import Counter
import json
from pathlib import Path

from defense import estimate_coverage
from deployment import map_tiles, usable_tile
from mechanics import mechanism_index
from routes import MAPS, round_routes
from simulation import SPEED, Simulation


def matrix():
    results = {}
    for sim in [SPEED]+[Simulation('standard', n) for n in range(1,11)]:
        for field in (['m01'] if sim == SPEED else sorted(set(MAPS.values()))):
            record = results.setdefault(sim.mode+'-'+field, dict(combinations=0, geometry=0, cameras={}))
            for n in range(1, sim.maximum+1):
                record['combinations'] += 1
                routes = round_routes(field, n, None, sim)
                boss = (routes.get('candidates') or [{}])[0].get('boss_id')
                if sim.is_leader(n) and not boss:
                    raise ValueError((field,sim.id,n,'missing_boss_candidates'))
                detail = estimate_coverage({}, field, n, boss, [], ['空弦'], sim, dict(unit='空弦'))
                if detail.get('status') != 'estimated':
                    raise ValueError((field,sim.id,n,detail['status']))
                assert detail['returned'] == len({(r['grid'], r['facing']) for r in detail['rows']})
                record['geometry'] += 1
                camera = 'leader' if sim.is_leader(n) else 'normal'
                record['cameras'][camera] = {k:t.get('calibration','preview_required')
                    for k,t in map_tiles(field,n,sim).items() if usable_tile(t,n,sim)}
    return results


def evidence(path):
    counts = Counter()
    if path.is_file():
        with path.open(encoding='utf8') as stream:
            for line in stream:
                event = json.loads(line)
                if event['event']=='placement_evidence':
                    key = (event['mode_id'], event['map_id'], event['camera'], str(event['size']),
                           event['tile'], event['facing'], event['result'])
                    counts[key] += 1
    return [dict(key=k, n=v) for k,v in counts.items()]


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--output', type=Path, default=Path('.local/autonomy-inventory.json'))
    args = parser.parse_args()
    args.output.parent.mkdir(exist_ok=True, parents=True)
    result = dict(mechanisms=mechanism_index(), maps=matrix(),
                  placements=evidence(Path('.local/round-ledger.jsonl')))
    args.output.write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding='utf8')
    print(result['mechanisms']['counts'], sum(v['geometry'] for v in result['maps'].values()), args.output)
