"""Install the season data pinned in assets/current.json without modifying the upstream checkout."""
import hashlib
import json
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.request import urlopen

ROOT = Path(__file__).resolve().parent
REVISION = json.loads((ROOT / 'assets/current.json').read_text(encoding='utf-8'))['assistant_revision']
BASE = 'https://api.github.com/repos/LBEILC/StrongholdAssistant'


def fetch(url):
    with urlopen(url, timeout=30) as response:
        return response.read()


def main():
    target = ROOT / '.local' / 'seasons' / REVISION
    target.parent.mkdir(parents=True, exist_ok=True)
    entries = json.loads(fetch(f'{BASE}/contents/data?ref={REVISION}'))
    files = {e['name']: e for e in entries if e['name'].endswith('.json') or e['name'] == 'sprite-model.onnx'}
    required = {'adapt_tactics.json', 'covenant_effects.json', 'strategies.json', 'strategy_portraits.json', 'operators.json', 'operator_profiles.json', 'garrison_routes.json', 'garrison_maps.json',
                'garrison_board_refs.json', 'garrison_spawns.json', 'bosses.json', 'enemies.json', 'covenants.json',
                'equipment.json', 'equipment_categories.json', 'equipment_effects.json', 'codex_extra.json', 'covenant_ids.json', 'round_income.json',
                'sprite-model-classes.json', 'sprite-model.onnx'}
    if not required.issubset(files):
        raise ValueError('Missing season files')
    with tempfile.TemporaryDirectory(dir=target.parent) as tmp:
        staged = Path(tmp) / 'data'
        staged.mkdir()

        def download(name):
            item = files[name]
            current = target / name
            nearby = ROOT.parent / 'StrongholdAssistant' / 'data' / name
            if current.is_file():
                try:
                    data = current.read_bytes()
                except PermissionError:
                    if name != 'sprite-model.onnx':
                        raise
                    data = fetch(item['download_url'])
                    cache = ROOT / '.local' / 'model-cache' / REVISION
                    cache.mkdir(parents=True, exist_ok=True)
                    if hashlib.sha1(b'blob ' + str(len(data)).encode() + b'\0' + data).hexdigest() != item['sha']:
                        raise ValueError(f'Git blob mismatch for {name}')
                    cached = staged / 'verified.onnx'
                    cached.write_bytes(data)
                    cached.replace(cache / name)
            elif nearby.is_file():
                data = nearby.read_bytes()
                local_blob = b'blob ' + str(len(data)).encode() + b'\0' + data
                if hashlib.sha1(local_blob).hexdigest() != item['sha']:
                    data = fetch(item['download_url'])
            else:
                data = fetch(item['download_url'])
            blob = b'blob ' + str(len(data)).encode() + b'\0' + data
            if hashlib.sha1(blob).hexdigest() != item['sha']:
                raise ValueError(f'Git blob mismatch for {name}')
            if name.endswith('.json'):
                json.loads(data.decode('utf-8-sig'))
            (staged / name).write_bytes(data)

        with ThreadPoolExecutor(5) as pool:
            list(pool.map(download, files))
        if target.exists():
            for name in files:
                if not (target / name).is_file():
                    (staged / name).replace(target / name)
        else:
            staged.rename(target)
    print(f'Verified {len(files)} files at {target}')


if __name__ == '__main__':
    main()
