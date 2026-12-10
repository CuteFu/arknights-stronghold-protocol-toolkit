"""Loopback-only match viewer. Control requests are scoped to one runner launch."""
import argparse
import ctypes
from functools import lru_cache
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import re
import secrets
from threading import Lock
from urllib.parse import urlsplit, parse_qs

from defense import attack_cells
from deployment import map_tiles, usable_tile
from routes import assistant_data, round_routes
from simulation import Simulation

ROOT = Path(__file__).resolve().parent
LOCAL = ROOT / '.local'
TOKEN = secrets.token_hex(24)
LOCK = Lock()


def logs():
    return sorted((p for p in LOCAL.glob('deepseek-*.jsonl')
                   if re.fullmatch(r'deepseek-[0-9a-f]{10}', p.stem) and not p.is_symlink()),
                  key=lambda p: p.stat().st_mtime_ns, reverse=True)


def events(path, offset=0):
    with path.open('rb') as stream:
        stream.seek(offset)
        for line in stream:
            if not line.endswith(b'\n'):
                break
            try:
                row = json.loads(line)
                if isinstance(row,dict):
                    yield stream.tell(), row
            except ValueError:
                continue


class Telemetry:
    def __init__(self):
        self.offset = 0
        self.waves = {}

    def update(self, path):
        if not path.exists():
            return
        if path.stat().st_size < self.offset:
            self.__init__()
        for self.offset, row in events(path, self.offset):
            event = row.get('event')
            if event not in ('battle_sample','effect_layers','combat_start'):
                continue
            key = row.get('run'), row.get('round')
            stats = self.waves.setdefault(key, dict(samples=0, layers=[], hp=[]))
            if event == 'battle_sample':
                stats['samples'] += 1
                stats['kills'] = row.get('kills')
                stats['total'] = row.get('total')
                stats['visible'] = list(row.get('bars', {}))
                if row.get('boss_hp_fraction_estimate') is not None:
                    stats['hp'].append(row['boss_hp_fraction_estimate'])
            elif event == 'effect_layers':
                stats['layers'].append([row.get('unit'),row.get('delta'),row.get('read_ms')])
            else:
                stats['opening_board'] = row.get('board')


TELEMETRY = Telemetry()


def layout(wave, settings):
    simulation = Simulation.from_state(settings)
    n = wave['round']
    tiles = map_tiles(wave.get('map_id'), n, simulation)
    cells = {k:dict(grid=t['grid'], terrain=t['terrain']) for k,t in tiles.items()
             if usable_tile(t,n,simulation)}
    profiles = assistant_data('operator_profiles')
    for unit in wave.get('board', []):
        tile = unit['tile']
        grid = unit.get('grid') or cells.get(tile,{}).get('grid') or tiles.get(tile,{}).get('grid')
        if not grid:
            continue
        cell = cells.setdefault(tile,dict(grid=grid))
        profile = profiles['operators'].get(unit['unit'], {})
        key = 'eliteRange' if unit.get('elite') else 'normalRange'
        offsets = profiles['ranges'].get((profile.get(key) or {}).get('base'))
        cell.update(unit=unit['unit'], facing=unit['facing'], elite=bool(unit.get('elite')),
                    reach=sorted(attack_cells(offsets,grid,unit['facing'])) if offsets else [])
    variants = round_routes(wave.get('map_id'), n, wave.get('boss_id'), simulation).get('variants', [])
    return dict(cells=cells, variants=variants)


@lru_cache(maxsize=4)
def timeline(path, size, modified):
    waves = {}
    current = 0
    meta = dict(phase='开局', settings={}, run=None)
    requests = {}
    for _, e in events(path):
        event = e.get('event')
        if event == 'settings':
            meta.update(settings=e, phase='开局', ended=False, control=None)
        elif event == 'match_bound':
            meta['run'] = e['run']
        elif event == 'strategy_confirmed':
            meta['strategy'] = e['strategy'].get('name')
        elif event in ('settlement','stopped'):
            meta.update(phase='已结算' if event=='settlement' else '已停止', ended=True,
                        outcome=e.get('outcome'), cleared=e.get('rounds_cleared'))
        elif event in ('round_begin','round_resume'):
            current = e['round']
            meta.update(phase='休整')
        elif event == 'combat_seen':
            meta.update(phase='战斗')
        elif event in ('focus_lost','focus_restored','control'):
            meta['control'] = e.get('state',event)
        if not current:
            continue
        w = waves.setdefault(current,dict(round=current, steps=[], model_ms=0, reads=[], board=[]))
        at = e['at'][11:19]
        if event == 'local':
            result = e.get('result') or {}
            state = result.get('state') or result
            if state.get('round')==current and state.get('phase')=='rest':
                for key in ('health','funds','remaining','shop_level','map_id'):
                    if state.get(key) is not None:
                        w[key] = state[key]
                if state.get('recognition_ms') is not None:
                    w['reads'].append(state['recognition_ms'])
                if state.get('board'):
                    w['board'] = state['board']['placements']
                    w['reserves'] = state['board'].get('tracked_reserves')
        elif event == 'decision' and e.get('stage')!='retrospective':
            context = e.get('context',{})
            if e.get('stage')=='rest' and context:
                w['board'] = context.get('board',w['board'])
                boss = context.get('boss')
                if isinstance(boss,dict):
                    w.update(boss_id=boss.get('id'), boss=boss.get('name'))
                w.update(map_id=context.get('map_id') or w.get('map_id'), observed=context.get('observed_layers'),
                         previous=context.get('previous_battle'))
                if context.get('funds') is not None:
                    w['funds'] = context['funds']
            w['model_ms'] += e.get('ms',0)
            w['steps'].append(dict(at=at, reason=e['output'].get('reason'), ms=e.get('ms')))
        elif event == 'action_request' and e.get('request_id'):
            requests[e['request_id']] = e['actions']
        elif event == 'action_receipt':
            actions = requests.get(e['request_id'],[])
            done = e.get('completed',[])
            for i, a in enumerate(actions[:len(done)+1]):
                w['steps'].append(dict(at=at, op=a['op'], unit=a.get('expected_unit'), tile=a.get('tile'),
                    status='ok' if i<len(done) else e.get('status'),
                    ms=done[i].get('duration_ms') if i<len(done) else None))
        elif event in ('combat_seen','round_end','round_end_correction'):
            w['seconds'] = e.get('seconds')
    return meta, waves


def live(meta):
    pid = meta['settings'].get('pid')
    if meta.get('ended') or not pid or os.name!='nt':
        return False
    kernel = ctypes.WinDLL('kernel32',use_last_error=True)
    kernel.OpenProcess.restype = ctypes.c_void_p
    handle = kernel.OpenProcess(0x100000,False,pid)
    if not handle:
        return False
    try:
        return kernel.WaitForSingleObject(ctypes.c_void_p(handle),0)==258
    finally:
        kernel.CloseHandle(ctypes.c_void_p(handle))


def state(path, number=0, command=None, launch=None):
    stat = path.stat()
    meta, waves = timeline(path,stat.st_size,stat.st_mtime_ns)
    settings = meta['settings']
    control = settings.get('control_id')
    active = bool(control and re.fullmatch('[a-f0-9]{32}',control) and live(meta))
    requested = ''
    if active:
        target = path.with_suffix('.'+control+'.control')
        if target.exists():
            requested = target.read_text('utf8')
        if command and launch == control and command in ('pause','resume','stop') and requested != 'stop':
            tmp = target.with_suffix('.tmp')
            tmp.write_text(command,'utf8')
            tmp.replace(target)
            requested = command
        elif command:
            raise ValueError('session_changed')
    elif command:
        raise ValueError('session_inactive')
    n = number or max(waves,default=0)
    wave = dict(waves.get(n,dict(round=n,board=[],steps=[],reads=[])))
    TELEMETRY.update(LOCAL/'round-ledger.jsonl')
    telemetry = TELEMETRY.waves.get((meta['run'],n),{})
    if telemetry.get('opening_board') is not None and telemetry['samples']:
        wave['board'] = telemetry['opening_board']
    return dict(**meta, active=active, requested=requested, rounds=list(waves), wave=wave,
                telemetry=telemetry, layout=layout(wave,settings) if n else {})


class Handler(BaseHTTPRequestHandler):
    def log_message(self,*args):
        pass

    def send(self, data, mime='application/json', status=200):
        body = (json.dumps(data,ensure_ascii=False) if mime=='application/json' else data).encode()
        self.send_response(status)
        self.send_header('Content-Type',mime+'; charset=utf-8')
        self.send_header('Cache-Control','no-store')
        self.send_header('X-Frame-Options','DENY')
        self.send_header('Content-Length',str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def handle_request(self, post):
        host = '127.0.0.1:'+str(self.server.server_port)
        url = urlsplit(self.path)
        if self.headers.get('Host') != host or (post and (self.headers.get('Origin')!='http://'+host
                or self.headers.get('X-Control')!=TOKEN or url.path!='/api/control')):
            return self.send({},status=403)
        if url.path=='/':
            return self.send((ROOT/'dashboard.html').read_text('utf8').replace('__CONTROL__',TOKEN),'text/html')
        if url.path not in ('/api/state','/api/control') or (not post and url.path!='/api/state'):
            return self.send({},status=404)
        params = {k:v[0] for k,v in parse_qs(url.query).items()}
        try:
            with LOCK:
                paths = {p.stem:p for p in logs()}
                path = paths.get(params.get('run')) if params.get('run') else next(iter(paths.values()),None)
                if not path:
                    return self.send(dict(runs=list(paths)),status=404 if post else 200)
                payload = state(path,int(params.get('round',0)),params.get('command') if post else None,params.get('launch'))
                payload.update(id=path.stem,runs=list(paths))
            self.send(payload)
        except (KeyError,ValueError,OSError,TypeError) as error:
            self.send(dict(error=type(error).__name__),status=409)

    def do_GET(self):
        self.handle_request(False)

    def do_POST(self):
        self.handle_request(True)


if __name__=='__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--port',type=int,default=8765)
    args = parser.parse_args()
    with ThreadingHTTPServer(('127.0.0.1',args.port), Handler) as server:
        print(f'http://127.0.0.1:{server.server_port}',flush=True)
        server.serve_forever()
