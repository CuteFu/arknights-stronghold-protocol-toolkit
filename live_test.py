"""Local-only test driver for an agent without persistent MCP stdio."""
import json
import secrets
import sys
import time
from datetime import datetime
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parent
ENDPOINT = ROOT / '.local' / 'live-test-endpoint.json'
LOG = ROOT / '.local' / 'live-test-timing.jsonl'


def serve():
    from pilot import execute, end_input_session
    from server import diagnose

    secret = secrets.token_urlsafe(24)
    run = datetime.now().astimezone().isoformat()
    last_finished = time.perf_counter()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            nonlocal last_finished
            if self.path != '/command' or self.headers.get('Authorization') != 'Bearer ' + secret:
                self.send_error(403)
                return
            started = time.perf_counter()
            gap_ms = round((started - last_finished) * 1000)
            at = datetime.now().astimezone().isoformat()
            command = {}
            try:
                size = int(self.headers.get('Content-Length', '0'))
                if not 0 < size <= 12000:
                    raise ValueError('invalid_request_size')
                command = json.loads(self.rfile.read(size))
                name = command.get('command')
                if name == 'diagnose':
                    result = diagnose()
                elif name == 'end':
                    result = end_input_session()
                elif name in ('start', 'state', 'actions', 'frame', 'wait_round', 'scout', 'prepare', 'ledger', 'opening',
                              'record_plan', 'record_reflection', 'placement_options', 'compare_lineup', 'configure_simulation', 'get_round_routes', 'strategy_catalog', 'select_strategy', 'scan_state', 'inspect', 'scan_items', 'suspend', 'resume', 'finish', 'restart', 'past_matches', 'scan_board', 'scan_bench', 'inspect_operator', 'inspect_enemy'):
                    result = execute(command.copy())
                else:
                    raise ValueError('unsupported_live_test_command')
            except Exception as error:
                result = {'error': str(error)}
            last_finished = time.perf_counter()
            duration = round((last_finished - started) * 1000)
            with LOG.open('a', encoding='utf-8') as stream:
                print(json.dumps({'run': run, 'at': at, 'driver_ms': duration,
                                  'gap_ms': gap_ms, 'command': command, 'result': result},
                                 ensure_ascii=False), file=stream)
            payload = json.dumps({'driver_ms': duration, **result}, ensure_ascii=False).encode('utf-8')
            self.send_response(200)
            self.send_header('Content-Type', 'application/json; charset=utf-8')
            self.send_header('Content-Length', str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

    with HTTPServer(('127.0.0.1', 0), Handler) as server:
        ENDPOINT.parent.mkdir(exist_ok=True)
        ENDPOINT.write_text(json.dumps({'port': server.server_port, 'secret': secret}), encoding='utf-8')
        print(f'Live test ready: {run}', flush=True)
        try:
            server.serve_forever()
        finally:
            if json.loads(ENDPOINT.read_text(encoding='utf-8')).get('secret') == secret:
                ENDPOINT.unlink()


def call(command):
    endpoint = json.loads(ENDPOINT.read_text(encoding='utf-8'))
    request = Request(f"http://127.0.0.1:{endpoint['port']}/command", data=command.encode('utf-8'),
                      headers={'Authorization': 'Bearer ' + endpoint['secret'], 'Content-Type': 'application/json'})
    with urlopen(request, timeout=190) as reply:
        print(reply.read().decode('utf-8'))


def command_line(args):
    if not args:
        return sys.stdin.read()
    if len(args) == 1 and (args[0].startswith('{') or args[0].startswith('[')):
        return args[0]
    command, *values = args
    try:
        if command == 'configure_simulation' and len(values) in (1, 2):
            return json.dumps({'command': command, 'mode': values[0],
                               'level': int(values[1]) if len(values) == 2 else None})
        if command == 'step':
            request_id, revision, action, *fields = values
            options = dict(field.split('=', 1) for field in fields)
            for field in ('slot', 'bench_slot', 'max_cost'):
                if field in options:
                    options[field] = int(options[field])
            return json.dumps({'command': 'actions', 'id': request_id, 'rev': int(revision),
                               'actions': [{'op': action, **options}]}, ensure_ascii=False)
        if command == 'wait_round':
            after, timeout = values
            return json.dumps({'command': command, 'after': int(after), 'timeout': float(timeout)})
        if command in ('start', 'state', 'frame', 'diagnose', 'end', 'scout', 'prepare', 'ledger', 'opening', 'strategy_catalog') and not values:
            return json.dumps({'command': command})
    except ValueError:
        pass
    raise SystemExit('Usage: live_test.py state | start | frame | diagnose | end | scout | prepare | ledger | '
                     'configure_simulation MODE [LEVEL] | wait_round AFTER SECONDS | step ID REV OP [KEY=VALUE ...] | < JSON')


if __name__ == '__main__':
    if sys.argv[1:] == ['serve']:
        serve()
    else:
        call(command_line(sys.argv[1:]))
