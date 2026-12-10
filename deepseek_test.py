"""Use DeepSeek's game decisions through the local, guarded game tools."""
import argparse
import json
import os
import time
from datetime import datetime
from pathlib import Path
from itertools import combinations
from urllib.error import URLError
from urllib.request import Request, urlopen
from uuid import uuid4

import hashlib
import cv2
from pydantic import ValidationError

from battle import Action
from opening import roster_cards, roster_options, roster_verified
from simulation import SPEED, Simulation
from planning import (compare_economy as forecast_economy, guidance as mode_guidance,
                      opportunities, sync_slots, transformation_options)
from experience import strategy_evidence, similar, review_facts, save_review
from mechanics import actor_profiles, shop_slots
from defense import Placement, estimate_coverage, growth_plan
from combat_analysis import wave_report
from deployment import TILES, usable_tile
from recognition import adjusted, crop
from routes import assistant_data, boss_details, SEASON
from server import (placement_options, compare_lineup, compare_economy, configure_simulation, finish, restart, apply, battle, end_input_session, observe, opening, prepare_round, scout_wave,
                    select_strategy, start_input_session)

ROOT = Path(__file__).resolve().parent
SYSTEM = """
你负责一局明日方舟卫戍协议个人模拟。按照本局模式、等级和回合预算决策。只回复JSON。
休整决策只返回顶层 actions、reason 和可选的 plan、history_refs（引用经验的局号列表）。经验是假设，按实际局面采纳或反驳。战术取舍由你决定。
如需比较，单独返回 {"query":{"unit":"干员名","tile":"可选格位","source_tile":"可选原格"}} 查询所有格和方向，或 {"query":{"remove":["H1"],"add":["干员名"]}} 试算阵容。每轮一次，省略不需要的字段。coverage 内旧评分只作摘要，可选任何合法位置。
休整格式 {"actions":[{"op":"buy","slot":2,"expected_unit":"蓝毒","max_cost":3},
 {"op":"deploy","expected_unit":"蓝毒","tile":"H2","facing":"east"}]}。
也可以用 deploy 部署已持有干员，或用 swap 替换指定格位，附 expected_displaced_unit。
bench 和 tracked_reserves 同时为空表示没有已知候补，不能把场上干员再次部署。出售多个同名候补之一时需明确 bench_slot。可用 op 还有 upgrade、refresh（均需 max_cost）、ready（单独回复）。
使用当前真实卡名、槽位及价格。可先买再部署，购买组合可能出现免费招募，需要重新观察。
候补接近满员时可单独提交sell并附expected_unit清理低价值候补，保留三连、领袖输出及关键叠层人选。候补满10人时不能买干员，优先用已有候补与道具，或做好准备。deploy 只能用于空格，替换必须使用 swap。
优先分配阻挡、空中路线远程和治疗。部署位动态变化。领袖轮按当前地图提供的可用格子决策。remaining为0时不能直接deploy。参考coverage.boss_moves把后排输出移到当前地图可用的前排格，满员时move会自动撤下再部署。也可单独撤下再用候补填位。对比boss_swap_options与coverage.after_retreat。单人覆盖且伤害缺口大时，评估增加第二、第三个输出位。additional_or_replace逐人给出增员后的队伍总秒伤和同格替换后的队伍总秒伤，当前各格秒伤见by_tile_dps。撤退只提交一个retreat，随后复读；每次仅释放一个部署位。recent_changes列出本轮成功操作，避免同一格反复换回旧人。
若最终是固定领袖，提前在正常轮布置可以朝领袖输出的远程，并在候补保留另一名远程。
使用planning估算达成击杀所需的持续输出秒数、优先三连和能完成盟约的候选，结合plan逐轮调整。领袖只有一名输出能覆盖时仍有伤害不足风险，尽早比较更强输出、增加覆盖人数、晋级和叠层的收益。前排附近要有治疗。参照每轮提供的领袖数据、射程分析与可操作格，兼顾这一轮的生存和最后一轮的输出。
领袖轮若有空位，请评估候补远程上场收益。
对已上场者可通过三连升级。保持主阵容，只有明确改善才换人。
仅在 empty_tiles 中部署，occupied_tiles 中的格子只能 swap。通过held_items核对装备，场上目标限equipment_targets。equipment_choices显示本轮取消过的装备。可换目标、保留装备，或附override_reason解释重试理由。领袖镜头下可选目标可能减少，考虑提前穿戴。swap 的 expected_unit 是新干员，expected_displaced_unit 是被换下者，注意使用装备和策略的收益。
已部署干员与候补同名时可以购买以晋级。整备区紧张时应优先换上强力候补，不要为无法部署的干员填满候补。
预算紧张时准备开战。每次最多四个动作。
参考layer_trades与conditional_acquire_effects判断买入、保留或复核后出售的收益，注意合并时不能按单张出售。盟约层数缺失表示未知。候补格位是推算的，预览核实的名字优先。
上一个方案若因候补满被拒，改用已有候补单独部署。不要重复提交被拒的购买。
调度中心升级能提高后续招募的可选等阶。优先考虑免费升级；付费时比较当前补强和后续来牌，升级尽量单独提交。
若有 pending_upgrade，上一方案的升级尚未完成。根据当前余额和价格重新决定单独升级或改用其他方案，避免重试失败的购买。
有可用干员和空格时强烈优先部署。考虑叠层和受阻时的领袖输出，优先覆盖同一个阻挡位的治疗和输出。
observed_layers是层数，planning.active_estimate按场上不同干员估算激活种类。满员仍可替换。领袖覆盖不足时比较future_moves与future_recruits，留意前移损失的治疗、阻挡支援和对空。领袖专用格留到对应回合。
若保留空位、放弃免费升级或留较多资金，ready 时在 JSON 顶层附 reason 说明具体取舍。无需每轮花光。
stalled 增加表示局面未改善，请换一种可执行方案。保留策略裁量权，路线与射程为基础估算。
可返回 {"query":{"economy":[{"op":"hold"},{"op":"upgrade"},{"op":"sell_upgrade","unit":"候补姓名"},{"op":"refresh","count":2},{"op":"buy","slot":1}],"horizon":3}} 比较预算。结合previous_battle检查血量损失与路线缺口，血条消失只作线索。
placement_options 列出每种站位本轮可操作的格子。可部署格为空时，可选择换人或其他动作。
"""


STYLES = {
    'normal': '自主权衡通关、经济和风险。',
    'explore': '条件相近时尝试历史样本少的可行策略或阵容。根据实际来牌调整，不强求新颖。',
    'experiment': '围绕指定问题尝试可行方案，说明观察指标。条件不符可放弃并解释，复盘说明证据与局限。'
}


FEATURES = ('guidance', 'memory', 'economy', 'review', 'history', 'layers', 'coverage')


def ablate(context, without):
    result = context.copy()
    if without == 'memory':
        result.pop('plan', None)
        result.pop('pending_upgrade', None)
    elif without == 'history':
        result.pop('past_matches', None)
        result.pop('strategy_history', None)
    elif without == 'layers' and 'economy' in result:
        result.pop('recent_layer_changes', None)
        result.pop('field_operators', None)
        result['economy'] = {k:v for k,v in result['economy'].items() if k not in
                             ('layer_trades','layer_basis','conditional_acquire_effects')}
    elif without == 'coverage':
        for key in ('coverage','projected_boss_coverage_if_board_unchanged','boss_moves','leader_comparison'):
            result.pop(key,None)
    elif without == 'economy' and 'economy' in result:
        result['economy'] = {k: v for k, v in result['economy'].items()
                             if k in ('shop_level', 'held_items', 'free_recruit', 'shop_items')}
    return result


def leader_choices(context):
    coverage = context.get('coverage') or {}
    gap = 'no_estimated_boss_coverage' in (context.get('alerts') or [])
    if not gap and not coverage.get('after_retreat'):
        return None
    moves = []
    seen = set()
    for candidate in coverage.get('boss_moves', []):
        pair = candidate.get('tile'), candidate.get('destination')
        if pair in seen or not candidate.get('after', {}).get('boss_cells'):
            continue
        seen.add(pair)
        moves.append(candidate)
    problem = ('当前没有已知攻击范围覆盖领袖。比较前移后的线路、治疗损失和保留原阵的理由。' if gap else
               '领袖仍有额外输出位。按additional_or_replace比较保留现有输出增员与同格替换，评估撤人损失。')
    return dict(problem=problem, after_retreat=coverage.get('after_retreat'),
                projections=(context.get('planning') or {}).get('projections'),
                alternatives=moves[:4], uncertain=coverage.get('unknown_placements', []))


def review_input(context, decision, left):
    prompt = {k: context.get(k) for k in (
        'round', 'funds', 'remaining', 'plan', 'shop', 'economy', 'bench', 'alerts', 'pending_upgrade',
        'available_actions', 'placement_options', 'excluded_actions', 'preflight', 'refresh_cost', 'board',
        'bench_full', 'last_error', 'recent_changes')}
    roll = (context.get('economy') or {}).get('refresh_option')
    if (roll and roll['funds_expiring_if_ready'] >= 4 and roll['funds_after'] >= 3
            and left > (24 if Simulation.from_state(context).is_leader(context['round']) else 18)
            and (context.get('last_error') or {}).get('reason') != 'refresh_charged_reobserve_shop'):
        prompt['compare'] = {
            'ready': {'carry': 0, 'shop_cards_kept': 0, 'benefit': '立即进入战斗'},
            'refresh_once': {**roll, 'carry': 0, 'shop_cards_kept': 0, 'deployed_units_lost': 0},
            'guidance': ('若决定跳过本店，开战与刷新都会放弃当前商品，未用资金也都会清空。'
                         '时间充裕且没有更好的确定收益时，建议先刷新一次，找装备、三连或能替换上场的输出。'
                         '满编仍可不撤人直接穿戴装备。临近时限、刷新失败或机会不佳可直接开战。')
        }
    prompt.update(stage='review', initial=decision, seconds_left=round(left, 2),
                  boss_moves=(context.get('coverage') or {}).get('boss_moves', []),
                  leader_comparison=leader_choices(context))
    return prompt


def purchase_intent(submitted, response, prior=None, request_round=None):
    state = response.get('state') or {}
    index = len(response.get('completed', []))
    if state.get('phase') != 'purchase_confirmation':
        # Portrait overlay can obscure the mode after selection. Only retain a matching
        # model request for the later, independently verified confirmation panel.
        if (request_round and state.get('phase') == 'unknown' and index < len(submitted)
                and response.get('status') == 'effect_unconfirmed'
                and (response.get('failure') or {}).get('reason') == 'input_requires_rest_phase'):
            action = submitted[index]
            if (action.get('op') == 'buy' and action.get('expected_unit') and action.get('slot')
                    and action.get('max_cost') is not None):
                return dict(round=request_round, expected_unit=action['expected_unit'],
                            max_cost=action['max_cost'], slot=action['slot'])
        return None
    card = state['purchase']
    if index >= len(submitted):
        return None
    action = submitted[index]
    if response.get('status') == 'stale_state':
        if (prior and action.get('op') == 'confirm_purchase' and index == 0
                and all(action.get(k) == prior[k] for k in ('slot','expected_unit','max_cost'))
                and state.get('round') == prior['round'] and card.get('slot') == prior['slot']
                and card.get('cost') is not None and card['cost'] <= prior['max_cost']):
            return prior
        return None
    retry_before_input = (action.get('op') == 'confirm_purchase' and
                          (response.get('failure') or {}).get('stage')=='before_input' and
                          response['status']=='purchase_confirmation_mismatch')
    if ((action.get('op') != 'buy' and not retry_before_input) or action.get('slot') != card['slot'] or not action.get('expected_unit')
            or None in (action.get('max_cost'),card.get('cost'),state.get('round')) or card['cost']>action['max_cost']):
        return None
    return dict(round=state['round'], expected_unit=action['expected_unit'],max_cost=action['max_cost'],
                slot=action['slot'])


def neutral_summary(coverage):
    # Scores remain available for legacy MCP consumers. Highlight dimensions and query limits here.
    if isinstance(coverage, list):
        return [neutral_summary(v) for v in coverage]
    if isinstance(coverage, dict):
        return {k:neutral_summary(v) for k,v in coverage.items() if k != 'score'}
    return coverage


def intent_key(action):
    return tuple(str(action.get(k) or '') for k in ('op', 'expected_unit', 'tile', 'destination', 'slot', 'effect', 'item_slot', 'facing', 'expected_displaced_unit', 'bench_slot'))


class Match:
    simulation = SPEED
    allow_fallback = False
    decision_id = None

    def __init__(self, budget, resume=None, without=None, simulation=SPEED):
        self.simulation = simulation
        self.without = without
        self.resumed = bool(resume)
        self.style = 'normal'
        self.focus = None
        self.control_id = uuid4().hex
        self.complete_opening = False
        self.budget = budget
        self.test_id = 'deepseek-' + uuid4().hex[:10]
        self.log = Path(resume) if resume else ROOT / '.local' / f'{self.test_id}.jsonl'
        self.api_key = os.environ['DEEPSEEK_API_KEY']
        self.profiles = assistant_data('operator_profiles')['operators']
        self.traits = {p['name']: p for p in assistant_data('operators')['operators']}
        self.covenants = {c['name']: c['activateCount'] for c in assistant_data('covenants')['covenants']}
        self.bench = {}
        self.seen_slots = {}
        self.failed_drags = set()
        self.unconfirmed_offers = set()
        self.failed_sales = set()
        self.full_notice = False
        self.last_error = None
        self.plan_feedback = None
        self.boss = None
        self.pool = []
        self.strategy = None
        self.plan = None
        self.rest_started = None
        self.interrupted_deploy = None
        self.pending_purchase = None
        self.reward_history = []
        self.equipment_resolutions = {}
        self.prior_start = {}
        self.run_id = None
        if resume:
            pending = []
            pending_round = None
            for line in self.log.read_text(encoding='utf-8').splitlines():
                event = json.loads(line)
                if event['event'] == 'settings':
                    self.style = event.get('style', 'normal')
                    self.focus = event.get('focus')
                    self.without = event.get('without')
                if event['event'] == 'match_bound':
                    self.run_id = event['run']
                if event['event'] == 'round_begin':
                    self.prior_start.setdefault(event['round'], datetime.fromisoformat(event['at']).timestamp())
                if event['event'] == 'round_end':
                    self.prior_start.pop(event['round'], None)
                result = event.get('result')
                names = result.get('boss_text', []) if isinstance(result, dict) else []
                if names:
                    self.boss = names[0]
                if event['event'] == 'strategy_confirmed':
                    self.strategy, self.plan, self.pool = event['strategy'], event['plan'], event['pool']
                if event['event'] == 'equipment_choice':
                    self.equipment_resolutions[(event['round'],event['unit'],event['incoming'])] = event
                if event['event'] == 'chosen_reward':
                    self.reward_history.append(dict(round=event['round'], choice=event['choice']))
                if event['event'] == 'plan_update':
                    self.plan = event['plan']
                if event['event'] == 'bench':
                    self.bench = {int(slot): name for slot, name in event['slots'].items()}
                    self.seen_slots = {int(slot): name for slot, name in event.get('preview_verified', {}).items()}
                if event['event'] == 'action_request':
                    pending = event['actions']
                    pending_round = event.get('round')
                    if not pending or pending[0].get('op') != 'confirm_purchase':
                        self.pending_purchase = None
                    self.decision_id = event.get('decision_id')
                    self.interrupted_deploy = None
                if event.get('tool') == 'apply' and isinstance(result, dict):
                    self.pending_purchase = purchase_intent(pending, result, self.pending_purchase, pending_round)
                if (event.get('tool') == 'apply' and isinstance(result, dict) and result.get('status') == 'effect_unconfirmed'
                        and result.get('state', {}).get('phase') == 'deployment_preview'):
                    index = len(result['completed'])
                    if index < len(pending) and pending[index]['op'] in ('deploy', 'swap'):
                        self.interrupted_deploy = pending[index]

    def record(self, event, **fields):
        with self.log.open('a', encoding='utf-8') as stream:
            row = {'at': datetime.now().astimezone().isoformat(), 'event': event, **fields}
            print(json.dumps(row, ensure_ascii=False), file=stream)

    def check_control(self):
        paused = None
        requested = False
        control = self.log.with_suffix('.'+self.control_id+'.control')
        while True:
            command = control.read_text('utf8') if control.is_file() else ''
            if command == 'stop' or (ROOT/'.local'/'STOP').exists():
                raise RuntimeError('stop_requested')
            if command == 'pause':
                if not requested:
                    self.record('control', state='paused')
                    requested = True
                time.sleep(.25)
                continue
            if requested:
                self.record('control', state='resumed')
                requested = False
            try:
                battle().window.check_foreground()
                if paused is not None:
                    self.record('focus_restored', seconds=round(time.monotonic()-paused, 2))
                return
            except RuntimeError as error:
                if str(error) != 'foreground_not_game':
                    raise
                if paused is None:
                    paused = time.monotonic()
                    self.record('focus_lost')
                time.sleep(.5)

    def local(self, fn, *args):
        self.check_control()
        start = time.perf_counter()
        try:
            result = fn(*args)
        except RuntimeError as error:
            if str(error) != 'capture_empty' or fn not in (observe, opening) or args:
                raise
            time.sleep(.18)
            self.check_control()
            result = fn()
        self.record('local', tool=fn.__name__, ms=round((time.perf_counter()-start)*1000), result=result)
        return result

    def decide(self, context, timeout=12):
        self.decision_id = uuid4().hex
        stage = context.get('stage')
        context = ablate({**context, **self.simulation.info(), 'budget_seconds': self.budget}, self.without)
        if stage in ('strategy','roster','rest','retrospective'):
            context.setdefault('play_style', dict(style=self.style, guidance=STYLES[self.style], focus=self.focus))
        if stage == 'strategy' and self.style == 'explore' and self.without != 'history':
            history = strategy_evidence(ROOT/'.local'/'round-ledger.jsonl',
                self.run_id or self.test_id, self.simulation.id, 'deepseek-flash')
            context['strategy_history'] = history
            context['choices'] = sorted(context['choices'],
                key=lambda card: history.get(card['name'], {}).get('samples', 0))
        guidance = '' if self.without == 'guidance' else mode_guidance(self.simulation)
        prompt = {
            'retrospective': '仅基于已核实动作复盘。选一个有证据的回合，返回JSON含evidence_round整数和六个简短字符串situation、choice、observed、hypothesis、alternative、check。按结算和剩余领袖生命核对目标是否达成。血条缺测时生存情况未知。区分执行失败、随机来牌、计时和策略，写出下一局可检验的不同方案。',
            'equipment_full': '装备已满。决定是否销毁旧装备以穿戴新装备。若已有确认销毁按钮，只可确认该位置或取消。返回JSON含slot和reason，slot=0表示取消，1或2表示销毁该位置的旧装备。资料不全时只能取消。',
            'supply': '根据当前阵容和效果自行选择一项战术决策、道具补给、机密商店免费装备或悬赏。悬赏比较新增敌人、对空能力、持续回合和击倒收益。仅可选有明确效果说明的卡。返回JSON含slot整数和reason。',
            'intel': '比较两侧盟约与敌方情报，输出JSON，必须含pool字段left或right及reason。',
            'strategy': '从完整候选中按原slot选择。开局场上激活盟约为0，enabled仅指本局允许出现。优先考虑play_style，探索时比较一个未试策略。返回JSON，含slot整数、backups两个不同备选编号数组、reason和plan。reason和plan各限60字，比较经济成长与直接战力收益，结合领袖、盟约和实际收益，避免依赖disabled盟约，incomplete仅表示阵容不完整。manual_activation为真时评估使用条件、操作支持与收益。建议仅供参考。',
            'correction': SYSTEM + '前一提案无法执行。禁止重复同一失败目标及槽位。若无法核对候补且只剩ready可行，可选ready。自拟合法actions和reason，或返回候选index（从0开始）和reason。结合新证据避免重复。',
            'final_ready': '已到开战时间。根据本轮实况作最后决定。若接受现有阵容，返回JSON {"actions":[{"op":"ready","override_reason":"简短说明实际覆盖与遗留风险"}]}，若必须停机则返回 {"actions":[],"reason":"原因"}。',
            'review': '复审开战前的机会，结合当前计划和时间。可维持原决定或改用合法动作。输出JSON含actions和reason。' + guidance,
            'roster': '仅从eligible_slots选择编队，每阶至多2人，可选不足2人时允许少选或空缺，避开禁用和未辨认卡位，结合策略和领袖。输出JSON含slots整数数组和reason。'
        }.get(stage, SYSTEM + guidance)
        request = Request('https://api.deepseek.com/chat/completions', data=json.dumps({
            'model': 'deepseek-flash', 'thinking': {'type': 'disabled'},
            'messages': [{'role': 'system', 'content': prompt},
                         {'role': 'user', 'content': json.dumps(context, ensure_ascii=False)}],
            'response_format': {'type': 'json_object'}, 'max_tokens': 1200 if stage in ('strategy','roster','retrospective') else 700, 'temperature': 0.2
        }, ensure_ascii=False).encode('utf-8'), headers={
            'Authorization': 'Bearer ' + self.api_key, 'Content-Type': 'application/json'})
        start = time.perf_counter()
        with urlopen(request, timeout=timeout) as reply:
            completion = json.load(reply)
        try:
            decision = json.loads(completion['choices'][0]['message']['content'])
        except json.JSONDecodeError:
            self.record('malformed_reply', stage=stage, reason=completion['choices'][0].get('finish_reason'))
            if stage in ('intel', 'roster', 'strategy', 'supply'):
                return {}
            raise
        if not isinstance(decision, dict):
            decision = {}
        if isinstance(decision.get('content'), dict):
            decision = decision['content']
        if isinstance(decision.get('history_refs'), list):
            available = {e['run'] for e in context.get('past_matches', [])}
            decision['history_refs'] = sorted({r for r in decision['history_refs'] if isinstance(r,str) and r in available})
        else:
            decision.pop('history_refs', None)
        self.record('decision', decision_id=self.decision_id, actor='model', stage=context.get('stage'), round=context.get('round'), context=context,
                    ms=round((time.perf_counter()-start)*1000), model=completion.get('model'),
                    usage=completion.get('usage'), output=decision)
        return decision

    def correct(self, context, rejected, proposed):
        choices = []
        funds = context['funds']
        available = context['available_actions']
        for op in ('upgrade', 'refresh'):
            cost = context[op + '_cost']
            if (op in available and None not in (cost, funds) and cost <= funds
                    and not context['economy']['free_recruit']
                    and (op != 'upgrade' or context['economy']['next_level'])):
                choices.append(dict(op=op, max_cost=cost))
        for card in context['shop']:
            if ('buy' in available and card['name'] and None not in (card['cost'], funds)
                    and card['cost'] <= funds and len(self.bench) < 10):
                choices.append(dict(op='buy', expected_unit=card['name'], slot=card['slot'], max_cost=card['cost']))
        comparison = leader_choices(context) if getattr(self, 'without', None) != 'coverage' else None
        if comparison and 'move' in available:
            for move in comparison['alternatives']:
                choices.append({k: move[k] for k in ('op','expected_unit','tile','destination','facing')})
        if 'ready' in available:
            choices.append(dict(op='ready'))
        choices = [a for a in choices if intent_key(a) not in rejected]
        self.record('repeat_blocked', round=context['round'], rejected=sorted(rejected), choices=choices)
        prompt = {k: context[k] for k in ('round', 'plan', 'funds', 'remaining', 'seconds_left', 'alerts',
                                          'previous_plan_feedback', 'excluded_actions', 'placement_options', 'bench')}
        prompt.update({k: context.get(k) for k in ('state_rev','board','shop','available_actions','economy','last_error','tracked_reserves','failed_deployment_slots','preview_verified_slots')})
        reply = self.decide(dict(prompt, stage='correction', choices=choices, leader_comparison=comparison, dependent_suffix=proposed[1:]), 3)
        index = reply.get('index')
        if not reply.get('actions') and type(index) is int and 0 <= index < len(choices):
            reply['actions'] = [choices[index]]
        actions = reply.get('actions')
        if (not isinstance(actions, list) or not actions or not isinstance(actions[0], dict)
                or intent_key(actions[0]) in rejected):
            raise RuntimeError('no_alternative_after_repeat')
        return reply

    def open_match(self):
        rejected = set()
        deadline = time.monotonic() + 230
        opened_here = False
        selected = set()
        roster_submitted = False
        roster_error = None
        while time.monotonic() < deadline:
            try:
                page = self.local(opening)
            except RuntimeError as error:
                if str(error) != 'capture_empty':
                    raise
                time.sleep(.25)
                continue
            phase = page['phase']
            if phase == 'mode_mismatch':
                raise RuntimeError('simulation_mode_mismatch')
            if phase is None:
                try:
                    view = self.local(observe)
                except RuntimeError as error:
                    if str(error) != 'capture_empty':
                        raise
                    time.sleep(.25)
                    continue
                if view['phase'] == 'unverified_hud':
                    raise RuntimeError('standard_round_unverified')
                if view['phase'] in ('supply', 'equipment_full', 'rest', 'settlement', 'deployment_preview', 'ready_confirmation', 'purchase_confirmation'):
                    if roster_submitted and view['phase'] == 'rest' and view.get('round') == 1:
                        selected.add('roster')
                    self.complete_opening = opened_here and selected == {'intel','strategy','roster'}
                    self.record('opening_audit', origin='menu' if opened_here else 'takeover',
                                confirmed=sorted(selected), missing=sorted({'intel','strategy','roster'} - selected))
                    self.rest_started = time.monotonic() - view['elapsed_ms'] / 1000
                    return view
                time.sleep(.25)
                continue
            if phase == 'difficulty':
                if 'begin' not in page['available_actions']:
                    result = self.local(opening, 'select_difficulty', phase, None, uuid4().hex)
                    if result.get('status') != 'selected':
                        raise RuntimeError(result.get('status', 'difficulty_unverified'))
                opened_here = True
                requests = [('begin', None)]
            elif phase == 'intel':
                self.boss = next(iter(page['boss_text']), None)
                pools = page['intel']['pools']
                self.record('opening_pools', pools=pools)
                choice = self.decide({'stage': phase, 'boss': page['boss_text'],
                                      'special_enemies': page['special_enemies'], 'pool_options': pools, 'secondary': page['intel']['secondary'],
                                      'incomplete': page['intel']['incomplete'], 'secondary_partial': page['intel'].get('secondary_partial', False)})
                if choice.get('pool') not in ('left', 'right'):
                    continue
                self.pool = pools[choice['pool']]
                requests = [('select_pool_' + ('right' if choice.get('pool') == 'right' else 'left'), None),
                            ('confirm_intel', None)]
            elif phase in ('strategy', 'strategy_selected'):
                cards = {c['slot']: c for c in page['choices'] if c['id'] not in rejected}
                if not cards:
                    raise RuntimeError('no_verified_strategy_available')
                choice = self.decide({'stage': 'strategy', 'boss': boss_details(self.boss) or self.boss,
                                      'covenants': page['covenants'], 'choices': list(cards.values())})
                slot = choice.get('slot')
                if type(slot) is not int or slot not in cards:
                    continue
                backups = choice.get('backups')
                alternatives = [cards[s]['id'] for s in backups if type(s) is int and s in cards
                                and s != slot][:2] if isinstance(backups, list) else []
                result = self.local(select_strategy, cards[slot]['id'], self.test_id+'-'+uuid4().hex, alternatives)
                if result['status'] == 'confirmed':
                    selected.add('strategy')
                    self.strategy = result['selected_strategy']
                    self.plan = (choice.get('plan') or choice.get('reason')) if self.strategy['slot'] == slot else None
                    self.record('strategy_confirmed', strategy=self.strategy, plan=self.plan, pool=self.pool, decision_id=self.decision_id)
                elif result['status'] == 'strategy_unverified':
                    rejected.update(item['target'] for item in result['attempts'])
                    rejected.add(cards[slot]['id'])
                elif result['status'] != 'opening_phase_changed':
                    raise RuntimeError(result['status'])
                continue
            else:
                frame = adjusted(battle().window.capture())
                cards = roster_cards(frame, battle().observer)
                eligible = roster_options(cards)
                groups = {tier: [list(pair) for n in range(3) for pair in combinations(slots, n)]
                          for tier, slots in eligible.items()}
                answer = self.decide({'stage': phase, 'cards': cards, 'eligible_slots': eligible,
                                      'choose_one_group_per_tier': groups, 'last_rejection': roster_error, 'boss': self.boss, 'strategy': self.strategy, 'plan': self.plan}, timeout=8)
                if not isinstance(answer.get('slots'), list):
                    continue
                picks = list(dict.fromkeys(s for s in answer.get('slots', [])
                                          if type(s) is int and 1 <= s <= 12 and not cards[s-1]['disabled']))
                if any(s not in eligible['V']+eligible['VI'] for s in picks) or any(
                        sum(s in possible for s in picks)>2 for possible in eligible.values()):
                    roster_error = dict(rejected=picks, reason='每阶只能选一组。合并两组输出 slots，最多4人。')
                    self.record('roster_rejected', **roster_error)
                    continue
                requests = [('toggle_roster', s) for s in picks]
                roster_page = page
                requests += [('confirm_roster', None)]
            for action, slot in requests:
                try:
                    response = self.local(opening, action, phase, slot, self.test_id+'-'+uuid4().hex)
                except RuntimeError as error:
                    if str(error) != 'opening_phase_changed':
                        raise
                    response = dict(status='opening_phase_changed')
                self.record('opening_action', action=action, slot=slot, decision_id=self.decision_id,
                            source=phase, result=response.get('status'), destination=response.get('phase'))
                if action == 'toggle_roster':
                    roster_page = response
                if action == 'confirm_roster':
                    roster_submitted = response.get('status') in ('reobserve','phase_changed') and roster_verified(roster_page,picks)
                    self.record('roster_audit', requested=picks, selected_v=roster_page.get('selected_v'),
                                selected_vi=roster_page.get('selected_vi'), verified=roster_submitted)
                if action == 'confirm_intel' and response.get('status') == 'phase_changed':
                    selected.add(phase)
                if response.get('status') == 'opening_phase_changed':
                    break
        raise RuntimeError('opening_did_not_reach_rest')

    def update_bench(self, actions, result):
        for record in result.get('completed', []):
            action = actions[record['index']]
            if action.op == 'sell':
                self.full_notice = False
                self.bench.pop(action.bench_slot, None)
                self.seen_slots.clear()
                self.failed_drags.clear()
                self.unconfirmed_offers.clear()
            if action.op in ('buy', 'confirm_purchase', 'deploy', 'swap', 'refresh', 'upgrade'):
                self.unconfirmed_offers.clear()
            if action.op in ('buy', 'confirm_purchase', 'deploy', 'swap'):
                self.seen_slots.clear()
                self.failed_drags.clear()
            if action.op in ('buy', 'confirm_purchase') and action.expected_unit in self.profiles:
                slot = next((i for i in range(1, 11) if i not in self.bench), None)
                if slot is not None:
                    self.bench[slot] = action.expected_unit
            if action.op in ('deploy', 'swap'):
                self.full_notice = False
                slot = record.get('bench_slot', action.bench_slot)
                self.bench.pop(slot, None)
                if action.expected_displaced_unit:
                    self.bench[slot] = action.expected_displaced_unit
        if result.get('state', {}).get('free_recruit'):
            # Merges consume spare copies. Track the remaining names, with the game verifying slots.
            tracked = result['state']['board']['tracked_reserves'].copy()
            for slot, name in tuple(self.bench.items()):
                if tracked.get(name, 0) > 0:
                    tracked[name] -= 1
                else:
                    self.bench.pop(slot)

    def submit(self, view, actions, actor=None):
        request_id = self.test_id+'-'+uuid4().hex
        if actor is None:
            actor = 'mechanical' if actions[0].op in ('confirm_ready', 'confirm_purchase', 'open_shop', 'cancel_deployment') else 'model'
        request_round = view['round'] or getattr(self, 'active_round', None)
        self.record('action_request', actor=actor, decision_id=self.decision_id, round=request_round, request_id=request_id, state_rev=view['state_rev'],
                    actions=[action.model_dump() for action in actions])
        try:
            response = self.local(apply, request_id, view['state_rev'], actions)
        except Exception as error:
            self.record('action_receipt', actor=actor, decision_id=self.decision_id, request_id=request_id,
                        round=request_round, state_rev=view['state_rev'], status='unverified_exception',
                        failure=str(error), completed=[], remaining=None, next_rev=None)
            raise
        self.record('action_receipt', actor=actor, decision_id=self.decision_id, request_id=request_id,
                    round=request_round, state_rev=view['state_rev'], status=response['status'],
                    completed=response.get('completed', []), failure=response.get('failure'),
                    remaining=[a.model_dump(exclude_none=True) for a in actions[len(response.get('completed', [])):]],
                    next_rev=response.get('state', {}).get('state_rev'))
        self.pending_purchase = purchase_intent([a.model_dump() for a in actions], response, self.pending_purchase, request_round)
        self.update_bench(actions, response)
        state = response.get('state', {})
        failure = response.get('failure', {})
        if failure.get('op') == 'sell':
            self.failed_sales.add((actions[0].bench_slot, actions[0].expected_unit))
            if failure.get('reason') in ('reserve_identity_mismatch','reserve_sell_button_unverified'):
                if state.get('phase') == 'rest' and not state['shop_open']:
                    self.last_error = failure
        if failure.get('reason') == 'confirmation_not_verified' and failure.get('op') == 'buy':
            a = actions[failure['index']]
            self.unconfirmed_offers.add((a.slot, a.expected_unit, state.get('funds')))
            notice = battle().observer.read(crop(adjusted(battle().window.capture()), (715, 723, 1200, 780)))
            if '干员已满' in ''.join(notice):
                self.full_notice = True
                self.record('bench_full_notice', round=view['round'], text=notice)
        if failure.get('reason') in ('deployment_preview_not_verified', 'deployment_unit_not_verified'):
            attempted = actions[failure['index']]
            self.failed_drags.add((attempted.bench_slot, attempted.tile))
        if state.get('phase') == 'deployment_preview' and state.get('preview_unit'):
            index = len(response.get('completed', []))
            if (response.get('failure', {}).get('reason') == 'deployment_unit_not_verified'
                    and index < len(actions) and actions[index].tile == state.get('preview_tile')):
                self.seen_slots[actions[index].bench_slot] = state['preview_unit']
        self.record('bench', slots=self.bench, preview_verified=self.seen_slots)
        if response['status'] != 'ok':
            self.last_error = response.get('failure') or {'reason': response['status']}
        elif actions[0].op not in ('open_shop', 'cancel_deployment'):
            self.last_error = None
        return response

    def candidate_slots(self, unit, bench, seen, reserves):
        confirmed = [s for s, name in seen.items() if name == unit]
        inferred = [s for s, name in bench.items() if name == unit and s not in seen]
        # After a mismatch, inspect other occupied slots by preview. Facing is
        # still gated on the operator's live name in Battle.plan_deploy.
        search = [s for s in bench if s not in seen and s not in inferred] if seen and reserves.get(unit) and not confirmed else []
        return confirmed + inferred + search

    def to_actions(self, view, output):
        self.plan_feedback = None
        bench = dict(self.bench)
        seen = dict(self.seen_slots)
        occupied = {p['tile']: p['unit'] for p in view['board']['placements']}
        proposed_actions = output.get('actions', []) if isinstance(output, dict) else None
        if not isinstance(proposed_actions, list):
            proposed_actions = []
        result = []
        reason = None
        for proposed in proposed_actions[:4]:
            try:
                action = Action.model_validate(proposed)
            except ValidationError:
                reason = 'invalid_action_fields'
                break
            if action.op in ('move', 'rotate', 'swap_field', 'retreat', 'use_strategy', 'use_item'):
                if action.op == 'use_item':
                    prior = getattr(self,'equipment_resolutions',{}).get((view['round'],action.expected_unit,action.effect))
                    if prior and prior['status']=='cancelled' and not action.override_reason:
                        reason = 'equipment_full_previously_cancelled_choose_other_target_or_explain_change'
                        break
                if action.op == 'use_item' and not action.tile:
                    targets = [tile for tile, unit in occupied.items() if unit == action.expected_unit]
                    if len(targets) == 1:
                        action.tile = targets[0]
                if not result and action.op in view['available_actions']:
                    result.append(action)
                    if len(proposed_actions) > 1:
                        reason = 'reobserve_after_field_operation'
                else:
                    reason = 'field_operation_requires_own_batch'
                break
            if action.op not in ('buy', 'deploy', 'swap', 'upgrade', 'refresh', 'ready', 'sell'):
                reason = 'unsupported_action'
                break
            if action.op not in view['available_actions']:
                reason = 'action_unavailable_in_observed_state'
                break
            if action.op == 'sell':
                slots = [s for s in self.candidate_slots(action.expected_unit, bench, seen, {})
                         if (s, action.expected_unit) not in self.failed_sales]
                if action.bench_slot:
                    slots = [s for s in slots if s == action.bench_slot]
                elif view['board']['tracked_reserves'].get(action.expected_unit, 0) > 1 or len(slots)>1:
                    reason = 'specify_duplicate_bench_slot'
                    break
                if not slots or result:
                    reason = 'sell_separately_with_known_bench_slot'
                    break
                action.bench_slot = slots[0]
                if len(proposed_actions) > 1:
                    reason = 'reobserve_after_sale'
                result.append(action)
                break
            if action.op == 'ready':
                if len(proposed_actions) == 1:
                    result.append(Action(op='ready', override_reason=action.override_reason))
                else:
                    reason = 'ready_requires_separate_decision'
                break
            if action.op == 'buy':
                if not action.expected_unit or action.slot is None or action.max_cost is None:
                    reason = 'buy_requires_slot_expected_unit_and_max_cost'
                    break
            if action.op == 'buy' and action.expected_unit in self.profiles:
                slot = next((i for i in range(1, 11) if i not in bench), None)
                if slot is None:
                    reason = 'bench_estimated_full_use_existing_reserve'
                    break
                bench[slot] = action.expected_unit
                seen.clear()
            if action.op == 'buy' and (action.slot, action.expected_unit, view['funds']) in self.unconfirmed_offers:
                reason = 'purchase_unconfirmed_choose_different_offer_or_use_bench'
                break
            if action.op in ('deploy', 'swap'):
                slots = [s for s in self.candidate_slots(action.expected_unit, bench, seen,
                                                        view['board']['tracked_reserves'])
                         if (s, action.tile) not in self.failed_drags]
                if not slots:
                    reason = 'reserve_slot_unknown_or_operator_not_owned'
                    break
                if (action.tile not in view.get('deployment_tiles', TILES)
                        or not usable_tile(TILES[action.tile], view['round'], self.simulation)):
                    reason = 'tile_unavailable_in_current_round'
                    break
                old = occupied.get(action.tile)
                if action.op == 'deploy' and old:
                    reason = 'deploy_target_occupied'
                    break
                if action.op == 'swap' and (not old or old != action.expected_displaced_unit):
                    reason = 'swap_target_mismatch'
                    break
                if action.facing is None and action.op == 'swap':
                    action.facing = next((p.get('facing') for p in view['board']['placements']
                                          if p['tile'] == action.tile), None)
                if action.facing is None:
                    reason = 'deployment_facing_required'
                    break
                slot = slots[0]
                action.bench_slot = slot
                bench.pop(slot, None)
                seen.clear()
                occupied[action.tile] = action.expected_unit
                if old:
                    bench[slot] = old
            result.append(action)
            if action.op in ('refresh', 'upgrade'):
                reason = 'reobserve_after_shop_change'
                break
            if action.op == 'buy' and view.get('free_recruit'):
                reason = 'reobserve_after_free_choice'
                break
        if not proposed_actions or len(result) < len(proposed_actions):
            self.plan_feedback = {'stage': 'before_submit', 'reason': reason or (
                'batch_limit' if proposed_actions else 'empty_action_list'),
                'accepted_prefix': len(result), 'unsubmitted': proposed_actions[len(result):]}
            self.record('plan_feedback', round=view['round'], **self.plan_feedback)
        self.record('validation', decision_id=self.decision_id, round=view.get('round'),
                    state_rev=view.get('state_rev'), accepted=len(result), reason=reason,
                    unsubmitted=proposed_actions[len(result):])
        return result

    def economy(self, view):
        level, cost, funds = view.get('shop_level'), view.get('upgrade_cost'), view.get('funds')
        next_level = level + 1 if level and level < 6 else None
        affordable = next_level is not None and cost is not None and funds is not None and funds >= cost
        return {'shop_level': level, 'rounds_after_this': max(0, self.simulation.leader - view['round']), 'next_level': next_level,
                'upgrade_cost': cost, 'affordable': affordable, 'free_upgrade': affordable and cost == 0,
                'funds_after_upgrade': funds - cost if affordable else None,
                'next_normal_shop_slots_observed': shop_slots(self.simulation, next_level),
                'free_recruit': view.get('free_recruit', False),
                'affordable_units': [c['name'] for c in view['shop'] if c['name'] in self.profiles
                                     and funds is not None and c['cost'] is not None and c['cost'] <= funds]}

    def play_round(self, first):
        self.failed_drags.clear()
        self.unconfirmed_offers.clear()
        self.failed_sales.clear()
        number = first['round'] or battle().ledger.current_round
        self.active_round = number
        if not number:
            raise RuntimeError('round_identity_unverified')
        started = self.rest_started if self.rest_started is not None else time.monotonic()
        original_wall_time = self.prior_start.pop(number, None)
        measured_start = (time.monotonic() - max(0, time.time()-original_wall_time)
                          if original_wall_time is not None else started)
        self.record('round_resume' if original_wall_time is not None else 'round_begin', round=number)
        # A resumed single-player round gets a fresh input budget. Wall time still includes the interruption.
        view = first
        previous_battle = wave_report(battle().ledger, number-1)
        scouted = False
        layer_key = None
        layer_revision = None
        layers = {}
        forecast_key = None
        boss_forecast = []
        fallback = False
        rejected = set()
        recent_changes = []
        last_inventory = None
        equipment_key = None
        held_items = []
        review_used = False
        open_failures = 0
        pending_confirmations = set()
        supply_reads = 0
        correction_exhausted = False
        final_ready_requests = 0
        query_result = None
        strategy_name = (self.strategy or {}).get('name')
        history = [] if self.without == 'history' else similar(
            battle().ledger, number, self.boss, strategy_name, self.pool, 'deepseek-flash', first.get('map_id'))
        self.record('retrieval', round=number, runs=[h['run'] for h in history])
        pending_upgrade = None
        previous = None
        stalled = 0
        reviewed = False
        for attempt in range(60):
            self.check_control()
            left = self.budget - (time.monotonic()-started)
            if view['phase'] == 'equipment_full':
                panel = view['replacement']
                decision = self.decide(dict(stage='equipment_full', round=number, panel=panel,
                                            board=view['board'], plan=self.plan, state_rev=view['state_rev']))
                slot = decision.get('slot')
                if type(slot) is not int or slot not in (0,1,2):
                    raise RuntimeError('invalid_equipment_choice')
                resolution = Action(op='resolve_equipment',slot=slot or None,expected_unit=panel['unit'],
                    effect=panel['incoming'],expected_displaced_unit=panel['worn'][slot-1]['name'] if slot else None)
                result = self.submit(view,[resolution])
                if result['status'] != 'ok':
                    raise RuntimeError(result['status'])
                view = result['state']
                resolution_key = (number,panel['unit'],panel['incoming'])
                self.equipment_resolutions[resolution_key] = dict(unit=panel['unit'],incoming=panel['incoming'],
                    worn=[r['name'] for r in panel['worn']], choice=slot, reason=decision.get('reason'),
                    status='pending_equipped_check' if slot else 'cancelled')
                self.record('equipment_choice', round=number, **self.equipment_resolutions[resolution_key])
                equipment_key = None
                continue
            if view['phase'] == 'supply':
                supply_reads += 1
                if not all(c.get('effect') for c in view['supply']) and supply_reads < 6:
                    time.sleep(.25)
                    view = self.local(observe)
                    continue
                if not any(c.get('effect') for c in view['supply']):
                    raise RuntimeError('supply_descriptions_unavailable')
                pick = self.decide(dict(stage='supply', round=number, board=view['board'], plan=self.plan,
                                        choices=view['supply'], state_rev=view['state_rev']))
                card = next((c for c in view['supply'] if c['slot'] == pick.get('slot')), None)
                if not pick:
                    continue
                if not card or not card['effect']:
                    if supply_reads < 8:
                        view = self.local(observe)
                        continue
                    raise RuntimeError('supply_unverified')
                result = self.submit(view, [Action(op='choose_supply', slot=card['slot'], effect=card['name'])])
                if result['status'] != 'ok':
                    raise RuntimeError(result['status'])
                award = dict(round=result['state'].get('round') or number, choice=card)
                self.record('chosen_reward', **award)
                open_failures = 0
                time.sleep(.45)
                self.reward_history.append(award)
                view = result['state']
                continue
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
                if (not self.pending_purchase or view.get('round') != self.pending_purchase['round']
                        or card['slot'] != self.pending_purchase['slot']):
                    raise RuntimeError('purchase_requires_matching_model_intent')
                key = (number, card['slot'], self.pending_purchase['expected_unit'], view.get('funds'), view.get('state_rev'))
                if key in pending_confirmations:
                    raise RuntimeError('purchase_recheck_requires_new_evidence')
                pending_confirmations.add(key)
                actions = [Action(op='confirm_purchase',slot=card['slot'],
                                  expected_unit=self.pending_purchase['expected_unit'],
                                  max_cost=self.pending_purchase['max_cost'])]
            elif view['phase'] == 'rest' and 'open_shop' in view['available_actions']:
                if open_failures >= 3:
                    raise RuntimeError('shop_did_not_open_check_overlay')
                if open_failures:
                    time.sleep(.5)
                    view = self.local(observe)
                    if view['phase']!='rest' or view['shop_open']:
                        continue
                open_failures += 1
                actions = [Action(op='open_shop')]
            elif view['phase'] == 'rest' and view['shop_open']:
                open_failures = 0
                if not scouted and left > 10:
                    enemies = self.local(scout_wave)
                    scouted = True
                    view = self.local(observe)
                    continue
                positions = view['board']['placements']
                if not view.get('map_id') and not positions:
                    for _ in range(3):
                        time.sleep(.25)
                        view = self.local(observe)
                        if view.get('map_id') or view.get('phase') != 'rest' or not view.get('shop_open'):
                            break
                    else:
                        raise RuntimeError('map_not_identified_empty_board')
                    continue
                board_key = (positions.copy(), view['remaining'])
                inventory = (board_key, view['board']['tracked_reserves'], sorted(self.failed_drags))
                if last_inventory != inventory:
                    try:
                        scan = battle().scan('bench', force=bool(self.failed_drags))
                        verified = sync_slots(scan.get('entries', []), inventory[1])
                        if scan.get('round') == number:
                            self.seen_slots = verified
                            self.bench = {s: u for s, u in self.bench.items()
                                          if u in inventory[1] and u not in verified.values()}
                            self.bench.update(verified)
                            self.record('scan_bench', round=number, slots=verified, ms=scan['total_ms'])
                    except (OSError, RuntimeError) as error:
                        self.record('scan_error', error=str(error))
                    last_inventory = inventory
                economy = self.economy(view)
                intel = battle().ledger.latest('opening_intel') or {}
                disabled = (intel.get('covenants') or {}).get('disabled', [])
                economy.update(opportunities(view, self.strategy, disabled))
                if self.without != 'economy' and view.get('funds') is not None:
                    scenarios = forecast_economy(view, self.strategy, facts=economy)['scenarios']
                    economy['budget_comparison'] = [s for s in scenarios if s['status']=='estimated'
                        and (s['option']['op'] in ('hold','upgrade','refresh') or
                             s.get('triple') or s.get('sale') and economy.get('upgrade_shortfall'))][:7]
                slots = view.get('item_slots', [])
                if slots != equipment_key:
                    held_items = []
                    if slots and left > 20:
                        held_items = self.local(battle().inventory, 2).get('items', [])
                        equipment_key = slots.copy()
                        view = self.local(observe)
                        continue
                    equipment_key = slots.copy()
                economy['held_items'] = held_items
                economy['transformation_options'] = transformation_options(view['board'], held_items, disabled)
                snapshot = (board_key, view.get('shop_level'), view['funds'], view['shop'], dict(self.seen_slots))
                stalled = stalled + 1 if snapshot == previous else 0
                if not stalled:
                    rejected.clear()
                    reviewed = False
                previous = snapshot
                if pending_upgrade and view.get('shop_level') and view['shop_level'] != pending_upgrade['level']:
                    pending_upgrade = None
                if not positions:
                    layers = {}
                elif layer_key is None or (layer_key != board_key and left > 25) or (
                        left > 15 and battle().ledger.pending_layers(number) and layer_revision != view['state_rev']):
                    current = battle()
                    t_layers = time.perf_counter()
                    layers = current.observer.covenant_layers(current.window.capture(), self.covenants)
                    self.record('layer_time', ms=round((time.perf_counter()-t_layers)*1000), round=number)
                    layer_revision = view['state_rev']
                    current.ledger.record('layer_read', round=number, state_rev=layer_revision, layers=layers)
                    self.record('covenant_layers', round=number, layers=layers)
                if self.simulation.is_leader(number) and layer_key != board_key:
                    self.local(battle().review_sprites, view)
                layer_key = board_key
                report = battle().preflight(view)
                reserves = view['board']['tracked_reserves']
                forecast_units = sorted(set(reserves) | set(economy['affordable_units']))
                forecast_state = (board_key, forecast_units)
                if number < self.simulation.leader and report.get('boss') and forecast_key != forecast_state:
                    forecast = estimate_coverage(battle().catalog, report.get('map_id'), self.simulation.leader, report['boss']['id'],
                                                 [Placement.model_validate(p) for p in positions], forecast_units, self.simulation)
                    boss_forecast = [{k: variant[k] for k in ('boss_targets', 'support_at_block', 'boss_blockers_on_path',
                                                              'healed_boss_blockers', 'boss_travel','stationary_spots',
                                                              'unhealed_boss_attackers')}
                                     for variant in forecast.get('variants', [])]
                    boss_forecast.append({'by_tile': forecast.get('deployed_ranges', {}),
                                          'future_moves': forecast.get('boss_moves', [])[:6],
                                          'future_recruits': forecast.get('calibrated_boss_candidates', [])[:5],
                                          'future_swaps': forecast.get('boss_swap_options', [])[:5],
                                          'low_damage_risk': any(len(v['boss_targets']) < 2
                                                                 for v in forecast.get('variants', []))})
                    forecast_key = forecast_state
                if report.get('boss'):
                    if self.simulation.is_leader(number):
                        forecast = report.get('coverage', {})
                    report['planning'] = growth_plan(positions, economy['affordable_units'], reserves, layers,
                                                     report['boss']['id'], forecast, self.strategy, view['board'].get('elite_reserves'),
                                                     self.simulation, number)
                left = self.budget - (time.monotonic()-started)
                reserve_seconds = 16 if self.simulation.is_leader(number) else 8
                if correction_exhausted or left <= reserve_seconds and (not self.allow_fallback or report.get('status') == 'needs_review'):
                    context = dict(stage='final_ready', round=number, seconds_left=round(left, 1), board=positions,
                                   alerts=report['alerts'], coverage=report.get('coverage'), funds=view['funds'],
                                   preflight=report.get('status'), state_rev=view['state_rev'], remaining=view['remaining'],
                                   request='时间接近上限，请评估已知缺口。若接受当前风险，单独提交ready并填写override_reason。')
                    if final_ready_requests < 3:
                        final_ready_requests += 1
                        reply = self.decide(context, 4)
                        revised = self.to_actions(view, reply)
                        if (revised and revised[0].op == 'ready'
                                and (report.get('status') != 'needs_review' or revised[0].override_reason)):
                            result = self.submit(view, revised)
                            view = result.get('state', view)
                            if (result['status'] == 'effect_unconfirmed' and view.get('phase')=='rest'
                                    and view.get('round') == number):
                                time.sleep(.42)
                                view = self.local(observe)
                                self.record('ready_not_observed', round=number, attempt=final_ready_requests)
                            elif result['status'] != 'stale_state':
                                final_ready_requests = 3
                            else:
                                self.record('ready_state_changed', round=number, attempt=final_ready_requests)
                            continue
                    if not self.allow_fallback:
                        self.record('held_before_ready', round=number, alerts=report['alerts'], reason='model_decision_required')
                        raise RuntimeError('model_decision_required')
                if left <= reserve_seconds or (self.allow_fallback and stalled >= 3 and view['funds'] == 0 and not economy['free_upgrade']
                                  and not self.bench and not reserves and not view.get('free_recruit')
                                  and 'ready' in view['available_actions'] and number < self.simulation.leader):
                    if self.simulation.is_leader(number) and report.get('status') == 'needs_review':
                        self.record('held_before_ready', round=number, alerts=report['alerts'], reason=self.last_error)
                        raise RuntimeError('boss_preflight_unresolved')
                    fallback = True
                    self.record('ready_fallback', round=number,
                                reason='time_budget' if left <= reserve_seconds else 'no_funds_or_reserves',
                                seconds_left=round(left, 2))
                    actions = [Action(op='ready')]
                else:
                    names = {p['unit'] for p in positions} | set(self.bench.values()) | set(self.seen_slots.values())
                    names.update(view['board']['tracked_reserves'])
                    names.update(card['name'] for card in view['shop'])
                    brief = {}
                    for unit in names:
                        if unit in self.profiles:
                            profile = self.profiles[unit]
                            brief[unit] = {k: profile.get(k) for k in
                                           ('profession', 'subProfession', 'position', 'blockCount')}
                            brief[unit]['dps'] = (profile.get('normalStats') or {}).get('dps')
                            brief[unit]['skill'] = (profile.get('normalSkill') or {}).get('description')
                            entry = self.traits.get(unit, {})
                            brief[unit]['tier'] = entry.get('tier')
                            brief[unit]['range_east'] = assistant_data('operator_profiles')['ranges'].get(
                                (profile.get('normalRange') or {}).get('base'))
                            brief[unit].update(stack=profile.get('stack'), consumes=profile.get('consumes', []),
                                covenants=entry.get('coreCovenants', []) + entry.get('additionalCovenants', []),
                                normal_traits=(entry.get('normal') or {}).get('traits', []),
                                elite_traits=(entry.get('elite') or {}).get('traits', []))
                    occupied = {p['tile']: p['unit'] for p in positions}
                    tiles = view.get('deployment_tiles', {})
                    options = {}
                    for position, terrain in [('远程', 'high'), ('近战', 'ground')]:
                        options[position] = {
                            'deploy': [t for t in tiles if tiles[t] == terrain and t not in occupied and view['remaining']
                                       and 'deploy' in view['available_actions']],
                            'swap': {t: occupied[t] for t in tiles if tiles[t] == terrain and t in occupied
                                     and 'swap' in view['available_actions']}}
                    battle().ledger.record('decision_snapshot', round=number, model='deepseek-flash', map_id=view.get('map_id'), boss=self.boss, strategy=strategy_name,
                                           pool=self.pool, units=[p['unit'] for p in positions], plan=self.plan,
                                           funds=view['funds'], shop_level=view.get('shop_level'), layers=layers,
                                           opportunities=economy, alerts=report.get('alerts', []))
                    context = {**self.simulation.info(), 'stage': 'rest', 'state_rev': view['state_rev'], 'map_id': report.get('map_id'), 'past_matches': history, 'strategy': self.strategy, 'plan': self.plan, 'pool': self.pool, 'round': number, 'seconds_left': round(left,1),
                               'funds': view['funds'], 'remaining': view['remaining'], 'shop': view['shop'],
                               'upgrade_cost': view.get('upgrade_cost'), 'refresh_cost': view.get('refresh_cost'),
                               'preflight':report.get('status'), 'leader_battle': self.simulation.is_leader(number), 'final_round': number == self.simulation.maximum, 'deployments_left': view['remaining'],
                               'economy': economy, 'pending_upgrade': pending_upgrade, 'stalled': stalled,
                               'board':positions, 'bench':self.bench, 'profiles':brief,
                               'preview_verified_slots':self.seen_slots, 'tracked_reserves':view['board']['tracked_reserves'],
                               'observed_layers':layers, 'activation_counts':self.covenants,
                               'previous_plan_feedback':self.plan_feedback,
                               'excluded_actions': sorted(rejected),
                               'failed_sales': sorted(self.failed_sales),
                               'failed_deployment_slots': sorted(self.failed_drags),
                               'unconfirmed_offers': [dict(slot=s, unit=u) for s,u,f in self.unconfirmed_offers
                                                      if f == view['funds']],
                               'bench_full':self.full_notice or len(self.bench) >= 10,
                               'available_actions':view['available_actions'], 'activation':view.get('activation'),
                               'placement_options': options,
                               'empty_tiles': {t: terrain for t, terrain in tiles.items()
                                               if t not in occupied and 'deploy' in view['available_actions']},
                               'occupied_tiles': {t: occupied[t] for t in tiles if t in occupied},
                               'planning': report.get('planning'), 'coverage': report.get('coverage'), 'boss': report.get('boss'),
                               'projected_boss_coverage_if_board_unchanged': boss_forecast,
                               'alerts': report.get('alerts', []),
                               'possible_groups': enemies.get('possible_groups', []) if scouted else [],
                               'enemies': enemies.get('enemies', []) if scouted else [], 'last_error': self.last_error}
                    if query_result:
                        context['query_result'] = query_result if query_result.get('state_rev') == view['state_rev'] else {'status':'expired'}
                    if previous_battle and not previous_battle.get('end_from_next_rest'):
                        previous_battle = wave_report(battle().ledger, number-1)
                    context['previous_battle'] = previous_battle
                    if self.without != 'layers':
                        context['recent_layer_changes'] = [dict(unit=e['unit'],op=e['op'],delta=e['delta'])
                            for e in battle().ledger.events if e['event']=='effect_layers' and e['round']==number][-4:]
                        context['field_operators'] = actor_profiles(positions, layers)
                    context['recent_changes'] = recent_changes[-6:]
                    if view.get('preview_mismatches'):
                        context['unavailable_tiles_with_actual_preview'] = view['preview_mismatches']
                    context['reward_history'] = self.reward_history
                    context['reward_reminder'] = '按效果检查持续条件、次数及已消耗情况。随机奖励以复读为准。'
                    context['coverage'] = neutral_summary(context.get('coverage') or {})
                    if 'no_estimated_boss_coverage' in report['alerts'] or context['coverage'].get('after_retreat'):
                        context['leader_comparison'] = leader_choices(context)
                    context['equipment_choices'] = [r for k,r in self.equipment_resolutions.items() if k[0]==number]
                    context['equipment_targets'] = {t:name for t,name in occupied.items() if t in tiles}
                    context['already_tried_swaps'] = [a for a in recent_changes if a['op'] == 'swap']
                    context['open_for_move'] = {t: v for t, v in tiles.items() if t not in occupied}
                    try:
                        decision = self.decide(context, min(12,max(3,left-5)))
                    except (TimeoutError, URLError, json.JSONDecodeError) as error:
                        self.record('decision_error', round=number, error=str(error))
                        view = self.local(observe)
                        continue
                    query = decision.get('query')
                    if isinstance(query, dict) and not query_result and left > 10:
                        try:
                            if 'economy' in query:
                                response = compare_economy(view['state_rev'],query.get('horizon',3),query['economy'])
                            elif 'unit' in query:
                                response = placement_options(view['state_rev'], query['unit'], query.get('tile'),
                                                             query.get('facing'), query.get('source_tile'), query.get('elite') is True)
                                if response.get('rows'):
                                    response['rows'] = [r for r in response['rows'] if r['supported_target'] or query.get('tile')]
                                    response['returned'] = len(response['rows'])
                            else:
                                response = compare_lineup(view['state_rev'], query.get('remove', []), query.get('add', []))
                            query_result = response
                        except (TypeError, ValueError, KeyError) as error:
                            query_result = dict(status='invalid_query', error=str(error), state_rev=view['state_rev'])
                        self.record('query', decision_id=self.decision_id, round=number, result=query_result)
                        view = self.local(observe)
                        continue
                    if isinstance(decision.get('plan'), (str, dict)) and decision['plan']:
                        self.plan = decision['plan']
                        self.record('plan_update', round=number, plan=self.plan, decision_id=self.decision_id,
                                    reason=decision.get('reason'), previous=context.get('plan'))
                    proposed = decision.get('actions')
                    if isinstance(proposed, list) and proposed and isinstance(proposed[0], dict):
                        key = intent_key(proposed[0])
                        if (proposed[0].get('op') == 'swap' and not proposed[0].get('override_reason')
                                and any(intent_key(a) == key for a in recent_changes)):
                            rejected.add(key)
                            context['excluded_actions'] = sorted(rejected)
                            context['previous_plan_feedback'] = {
                                'reason': '本轮已实际执行过相同换人。比较前移与其他选择。如有新收益可附override_reason。'}
                        if key in rejected:
                            try:
                                decision = self.correct(context, rejected, proposed)
                            except (TimeoutError, URLError, json.JSONDecodeError, RuntimeError) as error:
                                self.record('correction_blocked', round=number, error=str(error))
                                if not self.allow_fallback or report['status'] == 'needs_review':
                                    correction_exhausted = True
                                    view = self.local(observe)
                                    continue
                                if 'ready' not in view['available_actions']:
                                    raise
                                fallback = True
                                self.record('ready_fallback', round=number, reason='correction_blocked')
                                decision = {'actions': [{'op': 'ready'}], 'reason': 'correction_blocked'}
                            proposed = decision['actions']
                    if isinstance(proposed, list) and any(isinstance(a, dict) and a.get('op') == 'upgrade'
                                                          for a in proposed[:4]):
                        pending_upgrade = {'level': view.get('shop_level'), 'cost': view.get('upgrade_cost')}
                    actions = self.to_actions(view, decision)
                    if actions and actions[0].op == 'ready':
                        reason = str(decision.get('reason') or '').strip()
                        vacant = view['remaining'] and any(
                            report.get('coverage', {}).get('deploy_options', {}).get(u) for u in self.bench.values())
                        review = (vacant or economy['free_upgrade'] or economy['free_refresh'] or pending_upgrade
                                  or economy['triple_options'] or (view['funds'] or 0) >= 3)
                        high_value = bool(economy['triple_options']) or (economy['expires_on_ready'] and (view['funds'] or 0) >= 3)
                        moves = report.get('coverage', {}).get('boss_moves', [])
                        if moves and 'no_estimated_boss_coverage' in report.get('alerts', []):
                            review = high_value = True
                        self.record('ready_review', round=number, reason=reason, economy=economy,
                                    remaining=view['remaining'], stalled=stalled, pending_upgrade=pending_upgrade)
                        if self.without != 'review' and review and not reviewed and not review_used and (not reason or high_value) and left > 14 and (moves or report.get('status') != 'needs_review'):
                            review_used = True
                            reviewed = True
                            remaining_time = self.budget-(time.monotonic()-started)
                            review_context = review_input(context, decision, remaining_time)
                            initial_id = self.decision_id
                            try:
                                reply = self.decide(review_context, 2.8)
                                revisions = self.to_actions(view, reply)
                                if revisions and intent_key(revisions[0].model_dump()) not in rejected:
                                    actions = revisions
                                else:
                                    self.decision_id = initial_id
                            except (TimeoutError, URLError, json.JSONDecodeError) as error:
                                self.decision_id = initial_id
                                self.record('review_timeout', round=number, error=str(error))
                    if not actions:
                        if isinstance(proposed, list) and proposed and isinstance(proposed[0], dict):
                            rejected.add(intent_key(proposed[0]))
                        view = self.local(observe)
                        continue
            elif view['phase'] == 'deployment_preview':
                if 'cancel_deployment' not in view['available_actions']:
                    raise RuntimeError('deployment_preview_tile_unresolved')
                if self.interrupted_deploy and self.interrupted_deploy['tile'] == view['preview_tile']:
                    if view.get('preview_unit'):
                        self.seen_slots[self.interrupted_deploy['bench_slot']] = view['preview_unit']
                    self.interrupted_deploy = None
                actions = [Action(op='cancel_deployment')]
            else:
                time.sleep(.25)
                view = self.local(observe)
                continue
            result = self.submit(view, actions, 'timer' if fallback and actions[0].op == 'ready' else None)
            for done in result.get('completed', []):
                if done['op'] in ('move', 'swap', 'retreat', 'rotate', 'swap_field', 'deploy'):
                    recent_changes.append(actions[done['index']].model_dump(exclude_none=True))
            if any(a['op'] == 'upgrade' for a in result.get('completed', [])):
                pending_upgrade = None
            elif pending_upgrade and result['status'] != 'ok':
                self.record('upgrade_pending', round=number, reason=result['status'], intent=pending_upgrade)
            failure = result.get('failure', {})
            if (failure.get('op') in ('deploy', 'swap') and result['status'] == 'effect_unconfirmed'
                    and result.get('state', {}).get('phase') != 'deployment_preview'
                    and failure.get('reason') != 'deployment_preview_not_verified'):
                scan = battle().scan('board', force=True)
                self.record('deployment_recheck', round=number, scan=scan)
                item = actions[failure['index']]
                actual = next((e for e in scan.get('entries', []) if e['tile'] == item.tile), None)
                if not actual or actual['unit'] != item.expected_unit:
                    self.failed_drags.add((item.bench_slot, item.tile))
                else:
                    placements = [p for p in view['board']['placements'] if p['tile'] != item.tile]
                    placements.append({'tile': item.tile, 'unit': item.expected_unit, 'facing': item.facing})
                    battle().ledger.record('board_review', round=number, placements=placements,
                                           source='sprite_reconciliation')
                    result['state'] = self.local(observe)
            new_view = result.get('state', view)
            if (result.get('status') not in ('ok', 'stale_state') and not result.get('completed')
                    and new_view.get('phase') == 'rest' and view.get('phase') == 'rest'):
                rejected.add(intent_key(actions[0].model_dump()))
            view = new_view
            if actions[0].op == 'ready' and result.get('status') in ('ok', 'effect_unconfirmed'):
                if view['phase'] in ('combat', 'settlement') or (view['round'] or 0) > number:
                    break
        else:
            raise RuntimeError('observation_limit_reached' if view['phase'] == 'unknown' else 'round_action_limit_reached')
        elapsed = time.monotonic()-measured_start
        self.record('round_end', round=number, seconds=round(elapsed,2), within_budget=elapsed <= self.budget,
                    ready_fallback=fallback)
        print(f'round {number}: prepare {elapsed:.2f}s ({"fallback" if fallback else "DeepSeek"})', flush=True)
        return self.wait_battle(number, view, measured_start)

    def wait_battle(self, number, view, rest_started):
        started = time.monotonic()
        combat_seen = False
        confirmations = 0
        deadline = started + (360 if self.simulation.is_leader(number) else 180)
        while time.monotonic() < deadline:
            self.check_control()
            if not combat_seen and view['phase'] == 'ready_confirmation':
                if confirmations >= 2:
                    raise RuntimeError('ready_confirmation_persisted')
                confirmations += 1
                result = self.submit(view, [Action(op='confirm_ready')])
                view = result['state']
                if result['status'] == 'ok':
                    seconds = round(time.monotonic()-rest_started, 2)
                    self.record('round_end_correction', round=number, seconds=seconds, reason='additional_ready_modal')
                continue
            if not combat_seen and view['phase'] == 'combat':
                deadline = time.monotonic() + (360 if self.simulation.is_leader(number) else 180)
                self.record('combat_seen', round=number, seconds=round(time.monotonic()-rest_started, 2))
                combat_seen = True
            if view['phase'] == 'settlement' or (view['phase'] == 'rest' and (view['round'] or 0) > number):
                self.rest_started = time.monotonic() - view['elapsed_ms'] / 1000
                self.record('battle_wait', round=number, seconds=round(time.monotonic()-started,2), result=view['phase'])
                return view
            time.sleep(.5)
            try:
                view = observe()
            except RuntimeError as error:
                if str(error) != 'capture_empty':
                    raise
        raise RuntimeError(f'battle_wait_timed_out_round_{number}')


    def reflect(self):
        ledger = battle().ledger
        try:
            if not ledger.latest('settlement') or ledger.latest('reflection'):
                return
            note = self.decide(dict(stage='retrospective', facts=review_facts(ledger)), 15)
            from acceptance import events, provenance
            audit = provenance(list(events(self.log)), require_review=False)
            eligible = self.complete_opening and not self.resumed and not self.allow_fallback and audit['autonomous']
            self.record('reflection', issues=audit['issues'], **save_review(ledger, 'deepseek-flash', note, eligible))
        except (OSError, ValueError, KeyError, TypeError, RuntimeError) as exc:
            self.record('reflection_failed', error=str(exc))


def select_simulation(mode, level, resume):
    saved = None
    if resume:
        with Path(resume).open(encoding='utf-8') as stream:
            settings = next((row for line in stream if (row := json.loads(line))['event'] == 'settings'), {})
        saved = Simulation.from_state(settings)
        if mode is None and level is None:
            return saved
    chosen = Simulation(mode or ('standard' if level is not None else 'speed'), level)
    if saved and saved != chosen:
        raise ValueError('resume_simulation_mismatch')
    return chosen


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--mode', choices=['speed', 'standard'])
    parser.add_argument('--level', type=int, choices=range(1, 11))
    parser.add_argument('--budget', type=float, default=70)
    parser.add_argument('--resume')
    parser.add_argument('--through', type=int, choices=range(1,11), help='last standard level, inclusive')
    parser.add_argument('--style', choices=STYLES)
    parser.add_argument('--focus', type=str.strip)
    parser.add_argument('--alternate-history', action='store_true')
    parser.add_argument('--games', type=int, default=1)
    parser.add_argument('--without', choices=FEATURES)
    parser.add_argument('--allow-ready-fallback', action='store_true', help='allow program-selected ready in compatibility runs')
    start = parser.add_mutually_exclusive_group()
    start.add_argument('--from-home', action='store_true')
    start.add_argument('--from-settlement', action='store_true')
    args = parser.parse_args()
    if args.resume and (args.style or args.focus or args.without):
        parser.error('resume inherits style, focus and exclusions from the original log')
    if bool(args.focus) != (args.style == 'experiment'):
        parser.error('use --style experiment together with --focus')
    if args.games < 1:
        parser.error('--games must be positive')
    if (args.from_settlement or args.from_home) and args.resume:
        parser.error('choose either --from-settlement or --resume')
    try:
        simulation = select_simulation(args.mode, args.level, args.resume)
    except ValueError as error:
        parser.error(str(error))
    if args.through and (simulation.mode != 'standard' or args.through < simulation.level):
        parser.error('--through requires standard start level <= end level')
    if args.alternate_history and (args.without or args.resume):
        parser.error('--alternate-history requires a fresh baseline')
    schedule = ([Simulation('standard', n) for n in range(simulation.level, args.through+1)]
                if args.through else [simulation])
    schedule = [s for s in schedule for _ in range(args.games)]
    build = hashlib.sha256()
    for path in sorted([*ROOT.glob('*.py'), *ROOT.glob('assets/*')]):
        if path.is_file():
            build.update(path.name.encode())
            build.update(path.read_bytes())
    configure_simulation(simulation.mode, simulation.level)
    match = Match(args.budget, args.resume, args.without, simulation)
    print(match.log, flush=True)
    launch_deadline = time.monotonic() + 75
    while start_input_session()['status'] != 'ok':
        if time.monotonic() > launch_deadline:
            raise RuntimeError('waiting_for_desktop_launcher')
        time.sleep(.7)
    try:
        for index, simulation in enumerate(schedule):
            if index:
                configure_simulation(simulation.mode, simulation.level)
                omitted = 'history' if args.alternate_history and index % args.games % 2 else args.without
                match = Match(args.budget, without=omitted, simulation=simulation)
                print(match.log, flush=True)
            match.allow_fallback = args.allow_ready_fallback
            if not args.resume:
                match.style, match.focus = args.style or 'normal', args.focus
            match.record('settings', style=match.style, focus=match.focus, control_id=match.control_id, pid=os.getpid(),
                         build=build.hexdigest(), prompt_version='autonomy-2', allow_ready_fallback=match.allow_fallback, **simulation.info(), revision=SEASON['assistant_revision'], budget=args.budget,
                         model='deepseek-flash', thinking='disabled', temperature=.2, without=match.without)
            if index or args.from_settlement or args.from_home:
                for step in ((finish, restart) if index or args.from_settlement else (restart,)):
                    result = match.local(step, uuid4().hex)
                    if result['status'] != 'ok':
                        raise RuntimeError(result['status'])
            if match.run_id:
                match.local(observe)
                if match.run_id != battle().ledger.run:
                    raise RuntimeError('resume_run_mismatch')
            view = match.open_match()
            if match.run_id and match.run_id != battle().ledger.run:
                raise RuntimeError('resume_run_mismatch')
            match.record('match_bound', run=battle().ledger.run)
            if match.strategy:
                battle().strategy = match.strategy
            if match.boss and view['phase'] == 'rest' and view['round'] != 15:
                match.local(prepare_round, match.boss)
                view = match.local(observe)
            while view['phase'] != 'settlement':
                view = match.play_round(view)
            match.record('settlement', outcome=view.get('outcome'), rounds_cleared=view.get('rounds_cleared'))
            print(json.dumps({'outcome':view.get('outcome'), 'rounds_cleared':view.get('rounds_cleared')}), flush=True)
            cv2.imwrite(str(match.log.with_suffix('.png')), adjusted(battle().window.capture()))
            match.reflect()
            if (ROOT/'.local'/'STOP_AFTER_MATCH').exists():
                break
        end_input_session()
    except Exception as error:
        match.record('stopped', cause=type(error).__name__, error=str(error))
        if str(error) == 'stop_requested':
            end_input_session()
            return
        try:
            cv2.imwrite(str(match.log.with_suffix('.png')), adjusted(battle().window.capture()))
        except (RuntimeError, OSError):
            pass
        raise


if __name__ == '__main__':
    main()
