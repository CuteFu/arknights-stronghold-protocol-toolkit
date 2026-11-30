"""Use DeepSeek's game decisions through the local, guarded game tools."""
import argparse
import json
import os
import time
from datetime import datetime
from pathlib import Path
from urllib.request import Request, urlopen
from uuid import uuid4

import cv2
from pydantic import ValidationError

from battle import Action
from defense import Placement
from deployment import TILES
from recognition import adjusted, crop
from routes import assistant_data
from server import apply, battle, end_input_session, observe, opening, prepare_round, scout_wave, start_input_session

ROOT = Path(__file__).resolve().parent
SYSTEM = """
你负责一局明日方舟卫戍协议极速模拟。回合休整预算70秒。只回复JSON。
开局格式 {"slot":1,"pool":"left"} 或编队 {"slots":[1,3,9,11]}。编队每阶至多2位，排除禁用。
休整格式 {"actions":[{"op":"buy","slot":2,"expected_unit":"蓝毒","max_cost":3},
 {"op":"deploy","expected_unit":"蓝毒","tile":"H2","facing":"east"}]}。
也可以用 deploy 部署已持有干员，或用 swap 替换指定格位，附 expected_displaced_unit。
bench_slot 由本地程序维护。可用 op 还有 upgrade、refresh（均需 max_cost）、ready（单独回复）。
使用当前真实卡名、槽位及价格。可先买再部署，购买组合可能出现免费招募，需要重新观察。
候补满10人时不能买干员，优先用已有候补与道具，或做好准备。deploy 只能用于空格，替换必须使用 swap。
优先分配阻挡、空中路线远程和治疗。部署位动态变化。地板 B1/B2 仅第9轮，普通格仅1–8轮。
在普通轮尽量保留一个部署名额给最终领袖前排。远程输出优先看其类型、路径及朝向。
第9轮若有空余部署位且候补有适用的现成远程，先部署候补再单独发送 ready。
对已上场者可通过三连升级。保持主阵容，只有明确改善才换人。
预算紧张时准备开战。每次最多四个动作。
"""


class Match:
    def __init__(self, budget, resume=None):
        self.budget = budget
        self.test_id = 'deepseek-' + uuid4().hex[:10]
        self.log = Path(resume) if resume else ROOT / '.local' / f'{self.test_id}.jsonl'
        self.api_key = os.environ['DEEPSEEK_API_KEY']
        self.profiles = assistant_data('operator_profiles')['operators']
        self.bench = {}
        self.last_error = None
        self.boss = None
        if resume:
            for line in self.log.read_text(encoding='utf-8').splitlines():
                event = json.loads(line)
                result = event.get('result')
                names = result.get('boss_text', []) if isinstance(result, dict) else []
                if names:
                    self.boss = names[0]
                if event['event'] == 'bench':
                    self.bench = {int(slot): name for slot, name in event['slots'].items()}

    def record(self, event, **fields):
        with self.log.open('a', encoding='utf-8') as stream:
            row = {'at': datetime.now().astimezone().isoformat(), 'event': event, **fields}
            print(json.dumps(row, ensure_ascii=False), file=stream)

    def local(self, fn, *args):
        start = time.perf_counter()
        result = fn(*args)
        self.record('local', tool=fn.__name__, ms=round((time.perf_counter()-start)*1000), result=result)
        return result

    def decide(self, context, timeout=12):
        request = Request('https://api.deepseek.com/chat/completions', data=json.dumps({
            'model': 'deepseek-flash', 'thinking': {'type': 'disabled'},
            'messages': [{'role': 'system', 'content': SYSTEM},
                         {'role': 'user', 'content': json.dumps(context, ensure_ascii=False)}],
            'response_format': {'type': 'json_object'}, 'max_tokens': 550, 'temperature': 0.2
        }, ensure_ascii=False).encode('utf-8'), headers={
            'Authorization': 'Bearer ' + self.api_key, 'Content-Type': 'application/json'})
        start = time.perf_counter()
        with urlopen(request, timeout=timeout) as reply:
            completion = json.load(reply)
        decision = json.loads(completion['choices'][0]['message']['content'])
        if isinstance(decision.get('content'), dict):
            decision = decision['content']
        self.record('decision', stage=context.get('stage'), round=context.get('round'),
                    ms=round((time.perf_counter()-start)*1000), model=completion.get('model'),
                    usage=completion.get('usage'), output=decision)
        return decision

    def open_match(self):
        deadline = time.monotonic() + 100
        while time.monotonic() < deadline:
            try:
                page = self.local(opening)
            except RuntimeError as error:
                if str(error) != 'capture_empty':
                    raise
                time.sleep(.25)
                continue
            phase = page['phase']
            if phase is None:
                try:
                    view = self.local(observe)
                except RuntimeError as error:
                    if str(error) != 'capture_empty':
                        raise
                    time.sleep(.25)
                    continue
                if view['phase'] in ('rest', 'settlement'):
                    return view
                time.sleep(.25)
                continue
            if phase == 'difficulty':
                requests = [('begin', None)]
            elif phase == 'intel':
                self.boss = next(iter(page['boss_text']), None)
                choice = self.decide({'stage': phase, 'boss': page['boss_text'],
                                      'special_enemies': page['special_enemies'], 'pool_options': ['left', 'right']})
                requests = [('select_pool_' + ('right' if choice.get('pool') == 'right' else 'left'), None),
                            ('confirm_intel', None)]
            elif phase == 'strategy':
                choice = self.decide({'stage': phase, 'recognized_strategy_choices': {'1': '阿米娅'},
                                      'note': '只选已经确认名字的策略'})
                requests = [('select_strategy', choice.get('slot', 1))]
            elif phase == 'strategy_selected':
                requests = [('confirm_strategy', None)]
            else:
                frame = adjusted(battle().window.capture())
                cards = []
                for i in range(12):
                    row, col = divmod(i, 6)
                    x, y = 718+197*col, 422+386*row
                    names = battle().observer.read(crop(frame, (x-57, y-5, x+65, y+28)))
                    disabled = battle().observer.read(crop(frame, (x-66, y+33, x+63, y+72)))
                    cards.append({'slot': i+1, 'tier': 'V' if row == 0 else 'VI', 'name': names,
                                  'disabled': any('禁用' in word for word in disabled)})
                answer = self.decide({'stage': phase, 'cards': cards}, timeout=8)
                picks = list(dict.fromkeys(s for s in answer.get('slots', [])
                                          if type(s) is int and 1 <= s <= 12 and not cards[s-1]['disabled']))
                requests = [('toggle_roster', s) for s in picks if s <= 6][:2]
                requests += [('toggle_roster', s) for s in picks if s > 6][:2]
                requests += [('confirm_roster', None)]
            for action, slot in requests:
                response = self.local(opening, action, phase, slot, self.test_id+'-'+uuid4().hex)
                if response.get('status') == 'opening_phase_changed':
                    break
        raise RuntimeError('opening_did_not_reach_rest')

    def update_bench(self, actions, result):
        for record in result.get('completed', []):
            action = actions[record['index']]
            if action.op in ('buy', 'confirm_purchase') and action.expected_unit in self.profiles:
                slot = next((i for i in range(1, 11) if i not in self.bench), None)
                if slot is not None:
                    self.bench[slot] = action.expected_unit
            if action.op in ('deploy', 'swap'):
                self.bench.pop(action.bench_slot, None)
                if action.expected_displaced_unit:
                    self.bench[action.bench_slot] = action.expected_displaced_unit
        if result.get('state', {}).get('free_recruit'):
            # Merges consume spare copies. Track the remaining names, with the game verifying slots.
            tracked = result['state']['board']['tracked_reserves'].copy()
            for slot, name in tuple(self.bench.items()):
                if tracked.get(name, 0) > 0:
                    tracked[name] -= 1
                else:
                    self.bench.pop(slot)

    def submit(self, view, actions):
        self.record('action_request', round=view['round'], actions=[action.model_dump() for action in actions])
        response = self.local(apply, self.test_id+'-'+uuid4().hex, view['state_rev'], actions)
        self.update_bench(actions, response)
        self.record('bench', slots=self.bench)
        self.last_error = None if response['status'] == 'ok' else response['status']
        return response

    def to_actions(self, view, output):
        bench = dict(self.bench)
        occupied = {p['tile']: p['unit'] for p in view['board']['placements']}
        proposed_actions = output.get('actions', [])
        if not isinstance(proposed_actions, list):
            return []
        result = []
        for proposed in proposed_actions[:4]:
            try:
                action = Action.model_validate(proposed)
            except ValidationError:
                continue
            if action.op not in ('buy', 'deploy', 'swap', 'upgrade', 'refresh', 'ready'):
                continue
            if action.op == 'ready':
                return [Action(op='ready')] if len(proposed_actions) == 1 else result
            if action.op == 'buy' and action.expected_unit in self.profiles:
                slot = next((i for i in range(1, 11) if i not in bench), None)
                if slot is None:
                    continue
                bench[slot] = action.expected_unit
            if action.op in ('deploy', 'swap'):
                slot = next((i for i, name in bench.items() if name == action.expected_unit), None)
                if slot is None or action.tile not in TILES:
                    continue
                old = occupied.get(action.tile)
                if action.op == 'deploy' and old:
                    continue
                if action.op == 'swap' and (not old or old != action.expected_displaced_unit):
                    continue
                action.bench_slot = slot
                bench.pop(slot)
                occupied[action.tile] = action.expected_unit
                if old:
                    bench[slot] = old
            result.append(action)
        return result

    def play_round(self, first):
        number = first['round']
        started = time.monotonic()
        self.record('round_begin', round=number)
        view = first
        scouted = False
        fallback = False
        rejected = 0
        for attempt in range(26):
            left = self.budget - (time.monotonic()-started)
            if view['phase'] == 'ready_confirmation':
                result = self.submit(view, [Action(op='confirm_ready')])
                view = result['state']
                if result['status'] == 'ok':
                    break
                continue
            if view['phase'] == 'combat' or (view['round'] or 0) > number or view['phase'] == 'settlement':
                break
            if view['phase'] == 'purchase_confirmation':
                card = view['purchase']
                if card['name'] and card['cost'] is not None:
                    actions = [Action(op='confirm_purchase', slot=card['slot'], expected_unit=card['name'],
                                      max_cost=card['cost'])]
                else:
                    raise RuntimeError('purchase_identity_unresolved')
            elif view['phase'] == 'rest' and 'open_shop' in view['available_actions']:
                actions = [Action(op='open_shop')]
            elif view['phase'] == 'rest' and view['shop_open']:
                if not scouted and left > 10:
                    enemies = self.local(scout_wave)
                    scouted = True
                    view = self.local(observe)
                    continue
                positions = view['board']['placements']
                if number == 9 and len(positions)+(view['remaining'] or 0) in (8, 9):
                    report = self.local(prepare_round, None, [
                        Placement.model_validate(p) for p in positions])
                else:
                    report = battle().preflight(view)
                if left <= 8 or rejected >= 4:
                    fallback = True
                    actions = [Action(op='ready', override_reason='单人限时基准触发保底准备' if number == 9 else None)]
                else:
                    brief = {card['name']: {k:self.profiles[card['name']].get(k) for k in
                                             ('profession', 'subProfession', 'position', 'blockCount')}
                             for card in view['shop'] if card['name'] in self.profiles}
                    for unit in self.bench.values():
                        brief[unit] = {k:self.profiles[unit].get(k) for k in
                                       ('profession', 'subProfession', 'position', 'blockCount')}
                    context = {'stage': 'rest', 'round': number, 'seconds_left': round(left,1),
                               'funds': view['funds'], 'remaining': view['remaining'], 'shop': view['shop'],
                               'upgrade_cost': view.get('upgrade_cost'), 'refresh_cost': view.get('refresh_cost'),
                               'board':positions, 'bench':self.bench, 'profiles':brief,
                               'bench_full':len(self.bench) >= 10,
                               'available_actions':view['available_actions'],
                               'tiles':{name: tile['terrain'] for name,tile in TILES.items()
                                        if bool(tile.get('boss_only'))==(number==9)},
                               'coverage': report.get('coverage'), 'boss': (report.get('boss') or {}).get('name'),
                               'enemies': enemies.get('enemies', []) if scouted else [], 'last_error': self.last_error}
                    actions = self.to_actions(view, self.decide(context, min(12,max(3,left-5))))
                    if not actions:
                        rejected += 1
                        self.last_error = 'choose_valid_action'
                        view = self.local(observe)
                        continue
            elif view['phase'] == 'deployment_preview':
                raise RuntimeError('deployment_preview_requires_recovery')
            else:
                time.sleep(.25)
                view = self.local(observe)
                continue
            result = self.submit(view, actions)
            rejected = 0 if result.get('completed') else rejected + 1
            view = result.get('state', view)
            if actions[0].op == 'ready' and result.get('status') in ('ok', 'effect_unconfirmed'):
                if view['phase'] in ('combat', 'unknown', 'settlement') or (view['round'] or 0) > number:
                    break
        else:
            raise RuntimeError('round_action_limit_reached')
        elapsed = time.monotonic()-started
        self.record('round_end', round=number, seconds=round(elapsed,2), within_budget=elapsed <= self.budget,
                    ready_fallback=fallback)
        print(f'round {number}: prepare {elapsed:.2f}s ({"fallback" if fallback else "DeepSeek"})', flush=True)
        return self.wait_battle(number, view)

    def wait_battle(self, number, view):
        started = time.monotonic()
        deadline = started + (210 if number == 9 else 150)
        while time.monotonic() < deadline:
            if view['phase'] == 'settlement' or (view['phase'] == 'rest' and (view['round'] or 0) > number):
                self.record('battle_wait', round=number, seconds=round(time.monotonic()-started,2), result=view['phase'])
                return view
            time.sleep(.5)
            try:
                view = observe()
            except RuntimeError as error:
                if str(error) != 'capture_empty':
                    raise
        raise RuntimeError(f'battle_wait_timed_out_round_{number}')


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--budget', type=float, default=70)
    parser.add_argument('--resume')
    args = parser.parse_args()
    match = Match(args.budget, args.resume)
    print(match.log, flush=True)
    launch_deadline = time.monotonic() + 75
    while start_input_session()['status'] != 'ok':
        if time.monotonic() > launch_deadline:
            raise RuntimeError('waiting_for_desktop_launcher')
        time.sleep(.7)
    try:
        view = match.open_match()
        if match.boss and view['phase'] == 'rest':
            match.local(prepare_round, match.boss)
            view = match.local(observe)
        while view['phase'] != 'settlement':
            view = match.play_round(view)
        match.record('settlement', outcome=view.get('outcome'), rounds_cleared=view.get('rounds_cleared'))
        print(json.dumps({'outcome':view.get('outcome'), 'rounds_cleared':view.get('rounds_cleared')}), flush=True)
        cv2.imwrite(str(match.log.with_suffix('.png')), adjusted(battle().window.capture()))
        end_input_session()
    except Exception as error:
        match.record('stopped', cause=type(error).__name__, error=str(error))
        try:
            cv2.imwrite(str(match.log.with_suffix('.png')), adjusted(battle().window.capture()))
        except (RuntimeError, OSError):
            pass
        raise


if __name__ == '__main__':
    main()
