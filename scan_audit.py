"""Compare saved frames with verified actions or independent per-frame labels."""
import argparse
from collections import Counter
from datetime import datetime
import json
from pathlib import Path

import cv2

from acceptance import events, distribution
from scanning import Scanner
from simulation import Simulation


def recorded_board(path):
    changes = []
    board = {}
    for e in events(path):
        if e.get('tool') != 'apply':
            continue
        result = e['result']
        state = result.get('state', {})
        if 'board' not in state:
            continue
        when = datetime.fromisoformat(e['at']).timestamp()*1000
        after = {p['tile']: p['unit'] for p in state['board']['placements']}
        if board != after:
            board = after
            changes.append((when-e['ms'], when, after))
    return changes


def expected_at(changes, ms):
    board = {}
    for start, end, after in changes:
        if start > ms:
            break
        if end+300 > ms:
            return None
        board = after
    return board


def audit(folder, labels=None):
    models = {}
    statistics = Counter()
    changes = {}
    durations = []
    errors = []
    for image in sorted(folder.glob('deepseek-*_*.jpg')):
        run, number, stamp = image.stem.split('_')
        if labels is None:
            if run not in changes:
                changes[run] = recorded_board(folder.parent/(run+'.jsonl'))
            expected = expected_at(changes[run], int(stamp))
        else:
            expected = labels.get(image.name)
        if expected is None:
            statistics['skipped'] += 1
            continue
        if run not in models:
            path = folder.parent / (run+'.jsonl')
            settings = next((e for e in events(path) if e['event'] == 'settings'), {}) if path.exists() else {}
            models[run] = Scanner(Simulation.from_state(settings))
            if path.exists():
                models[run].map_id = next((e['result']['map_id'] for e in events(path)
                                           if e.get('tool') == 'observe' and e['result'].get('map_id')), None)
        model = models[run]
        frame = cv2.imread(str(image))
        result = model.scan(frame, int(number), 'board', force=True)
        durations.append(result['ms'])
        actual = {r['tile']: r['unit'] for r in result['entries'] if r['unit']}
        statistics['frames'] += 1
        statistics['leader'] += model.simulation.is_leader(int(number))
        statistics['exact'] += actual == expected
        for row in result['entries']:
            key = row['tile']
            name = expected.get(key)
            if name == '?':
                statistics['occluded'] += 1
                continue
            statistics['cells'] += 1
            statistics['occupied'] += bool(name)
            statistics['presence_correct'] += row['occupancy'] == ('unit' if name else 'empty')
            statistics['name_correct'] += name is not None and row['unit'] == name
            if row['unit'] != name:
                errors.append((image.name, key, name, row['unit'], row['confidence'], row['badge']))
    return {'reference': 'external_labels' if labels is not None else 'action_history',
            'counts': statistics, 'ms': distribution(durations), 'errors': errors}


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('frames', type=Path)
    parser.add_argument('--labels', type=Path, help='JSON mapping image basename to tile -> unit, ? for occlusion')
    args = parser.parse_args()
    truth = json.loads(args.labels.read_text(encoding='utf-8')) if args.labels else None
    print(json.dumps(audit(args.frames, truth), ensure_ascii=False))
