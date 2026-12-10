# 卫戍协议操作与复盘手册

[返回项目首页](README.md) · [切换单人模式](#切换单人模式) · [开局与操作](#开局与操作) · [单模型对局和复盘](#单模型对局和复盘) · [战斗反馈与本地看板](#战斗反馈与本地看板)

开发进度与验收标准见 [单模型自主决策开发计划（P1–P6）](MODEL_AUTONOMY_PLAN.md) 和 [上一轮功能与实测记录](ROADMAP.md)。

适用于明日方舟官方 PC 客户端「规程·序列 I」的单人极速模拟及标准模拟（规程等级 1–10）。标准模拟已逐级实测 1–10 级，各等级和地图的验证范围见[阶段记录](AUTONOMY_RESULTS.md)。MaaFramework 按窗口截图，RapidOCR 在本机识别 HUD 和商店，MCP 通过 stdio 返回 JSON。

```powershell
uv sync --locked --python 3.13 --index https://mirrors.aliyun.com/pypi/simple/
.\.venv\Scripts\python.exe -X utf8 sync_season.py
.\.venv\Scripts\python.exe -X utf8 server.py diagnose
.\.venv\Scripts\python.exe -X utf8 server.py observe
```

MCP 服务名为 `arknights-stronghold-protocol-mcp`。启动命令使用本目录 `.venv\Scripts\python.exe` 的绝对路径，参数为 `-X utf8` 和本目录 `server.py` 的绝对路径。重新启动 Codex 或开启新的会话后可使用 `diagnose`、`observe`、`inspect`、`apply`、`wait_for_change`、`stop`。

仓库附带 [Codex Skill](skills/arknights-stronghold-protocol/SKILL.md)。配置好 MCP 服务后，可将 `skills/arknights-stronghold-protocol` 整个目录复制到 `$CODEX_HOME/skills/`，默认位置为 `~/.codex/skills/`。

## 切换单人模式

在每局开始前配置一次，同一个 MCP 服务进程会记住选择。重启后默认使用极速模拟。配置只改变工具规则，游戏中的选择由开局步骤完成。

| 模式 | MCP 调用 | DeepSeek 启动参数 | 领袖回合 |
| --- | --- | --- | --- |
| 极速模拟 | `configure_simulation(mode="speed")` | `--mode speed` 或省略 | 9 |
| 标准模拟 | `configure_simulation(mode="standard", level=1)` | `--mode standard --level 1` | 14，规程等级 5–10 另检查是否进入第 15 回合 |

1. 在个人模拟难度页调用 `opening()`。若返回 `select_difficulty`，调用 `opening(action="select_difficulty", phase="difficulty", request_id="pick-01")`。程序会根据可见等级滚动，点击目标并复读当前选择。每次操作换用新的请求 ID。
2. 仅在确认选中后调用 `opening(action="begin", phase="difficulty", request_id="begin-01")`。DeepSeek 启动器会代办这两步。遇到 `difficulty_locked_or_unverified`、`mode_mismatch` 或 `unverified_hud` 时检查当前页面和等级，避免在错误规则下继续操作。
3. 切换模式或等级后重新观察，旧的 `state_rev` 会失效。按资料版本、模式、等级检索历史。旧日志默认归入极速，`--resume` 自动恢复原配置，冲突时拒绝恢复。`acceptance.py --campaign` 仅合并同模式同等级的日志。

标准模式使用赛季基础收入表，第 7 回合起的收入属于估计。升店费以当时画面为准。地图匹配和路线查询支持当前资料库的 10 张单人地图。沙漠以外标记为 `projected` 的格位由已有坐标和地形推算，实际部署需核对预览。以 `observe.deployment_tiles` 为准，列表为空时不要猜落点。高等级盟约读取出现 `secondary_partial` 时，未显示的附加盟约仍然未知。

已在实机验证个人难度页、双位数回合、道具补给、战术决策及结算。隐藏回合和各地图落点单独核验。离线回归可运行 `.\.venv\Scripts\python.exe -X utf8 -m unittest discover -q`。相邻 StrongholdAssistant 源码缺少样图时，对应图片测试会跳过。

## 开局与操作

进入个人模拟后，在资源管理器中双击 `Start-Game-Input.cmd`，在 Windows 管理员确认中选择「是」，再切回游戏。Codex 调用 `start_input_session` 连接输入代理。重启 Codex、MCP 或 `live_test.py` 后，再调用同一工具即可连接原代理。代理绑定当前游戏窗口，只接受本机已认证的游戏输入。对局结束时调用 `end_input_session`（测试命令为 `live_test.py end`），关闭游戏窗口也会自动结束代理。更新输入代理本身或它加载的模板时，需要结束旧代理并重新启动一次。

`observe` 返回回合、生命、资金、部署余量、刷新与升级费用、调度中心等级和当前商店卡槽。资料库对应 2026-12-02 的规程更新。运行 `sync_season.py` 从 [StrongholdAssistant](https://github.com/LBEILC/StrongholdAssistant/tree/384be580bb034b7db8b96c729880fc2db2e02f92/data) 下载固定版本 JSON 并逐个核对 Git 哈希，快照放在 `.local/seasons`，缺少快照时回退到相邻源码目录。更新后重新启动 MCP 以加载新资料。`inspect(kind="detail_text")` 可读取已经打开的详情文字，OCR 结果需要核对。

`apply` 接受语义动作。每笔购买需提供预期卡名与最高支出。动作逐项确认，歧义停止，`request_id` 防止同一进程内重发，进程重启后拒绝重复使用已记录的 ID。日志保存在 `.local/actions.jsonl`，记录开始与结束时间、整批耗时和各成功动作的耗时。

先在休整期且商店打开的画面运行 `window.py --toggle`，对比 `.local/probe.png` 和 `.local/probe-after.png`，确认开关动作确实改变游戏画面。如果看到 `foreground_not_game`，先切回游戏。如果已经在前台但游戏拒绝输入，查看任务管理器「详细信息 → 特权（部分系统显示为“已提升”）」的 `Arknights.exe` 和运行输入代理的 `python.exe`，以确定是否由不同的权限级别导致。

`opening` 识别个人模拟的难度页、开局情报、策略页和自选编队页。先读取当前阶段及可用动作，再提交该阶段与新的请求 ID。情报页读取核心盟约和附加盟约，确认选边后更新本局适用性。自选编队按屏幕从左到右、从上到下编号。游戏倒计时可能自动进入下一页。

`strategy_catalog()` 提供当前模式的策略列表，slot 是当前资料库序号。bonds 区分禁用、阵容不完整、可用和未知。解锁条件由赛季库提供，账号实际可选性由页面核对。建议基于策略机制和本局条件，供模型参考。manual_activation 表示需要手动使用效果。

`select_strategy(name="以己之长", backups=["华法琳", "阿米娅"], request_id="match42-strategy")` 支持策略名、发起人或 ID。程序回到顶部后按滚动条位置调整步长，识别卡片头像并核对详情。默认核对成功后确认，传 confirm=False 可停在选中状态。每次请求使用新的 request_id。修改输入代理后需重启代理和 MCP。

`apply` 支持 `deploy` 和 `swap`。单独提交 sell 时指定候补的 bench_slot 和 expected_unit，程序核对名字、出售按钮、部署余量和资金增加。沙漠普通场地的坐标包括 H1–H5 和 G1–G9。沙漠领袖场地支持 B1、B2，以及经过实机换人验证的 H5。满员时优先查看 coverage.boss_moves 和 coverage.boss_swap_options，此时不返回新增部署候选。传 `bench_slot`（从右向左，最右为 1）、`expected_unit`、`tile` 和 `facing`，换人另传 `expected_displaced_unit`。MCP 核对部署预览、目标格画面和剩余部署量，新增部署时余量应减一，换人时余量应相同。结果中的 `facing_source: input_gesture` 表示朝向来自执行的手势。若预览仍开着且校验失败，先在游戏界面取消预览并重新观察。部署容量以游戏显示的剩余量为准，「人事部文档」可把最大可部署人数变为 9。

`scout_wave` 操作右上角黄色敌情预览并读取本波敌人。若预览原本已打开，保留其打开状态。面板未能识别时用游戏截图复核。`inspect(kind="wave")` 仍可只读已打开的面板。

`prepare_round` 使用当前资料库的路线、地形与干员射程估算飞行路线覆盖、可攻击领袖的站位及治疗范围。可传界面确认过的 `boss_id` 和 `placements`。工具用逻辑棋盘估算覆盖，planning 列出三连和盟约候选、领袖基础防御、射程内各站位的单目标秒伤以及连续输出所需秒数。估算采用基础属性、技能系数、部分策略及盟约，实际输出还受转火、伪装、走位和控制影响。估算命中格只表示射程相交，不能保证伤害足够。每次 `ready` 都返回开战前检查，领袖回合遇到关键缺口会返回 `preflight_needs_review`。在有意继续的测试中用 `override_reason` 记录原因。

`round_ledger` 按回合返回购买项目、实际扣款、已记录的站位和未确认的扣款。战斗期间的观察会按约 1.5 秒的目标间隔采样我方生命、敌人计数和领袖血条估值。日志在 `.local/round-ledger.jsonl`。本地测试桥提供 `scout`、`prepare` 和 `ledger`，与对应 MCP 工具共用实现。

单人限时测试可在启动输入代理并配置 `DEEPSEEK_API_KEY` 后运行 `.\.venv\Scripts\python.exe -X utf8 deepseek_test.py --budget 70`。每局的 `.local/deepseek-*.jsonl` 记录模型决策、实机动作及耗时。`round_end.seconds` 从首次观察到休整画面算到准备操作结束，`combat_seen.seconds` 算到首次识别战斗画面。后一项包含过场与轮询延迟。若中途修复程序，可用 `--resume 日志路径` 继续，当前回合的总计时包含停机时间。

部署预览若显示了另一名干员，`observe` 在能定位唯一格位时给出 `preview_tile`、`preview_unit` 和 `cancel_deployment`。测试程序按预览纠正候补格记录，取消后重新规划。领袖波的 `coverage.calibrated_boss_candidates` 给出有望覆盖领袖、且已标定操作坐标的候选格和朝向。

排查模型提出但未完成的动作时，按时间对照 `decision`、`plan_feedback` 和 `action_request`。后者的 `request_id` 对应 `.local/actions.jsonl` 的执行记录。批次遇到第一个本地拒绝的动作即截断，日志保留未提交部分和原因。已提交批次的 `completed` 给出核验成功的动作，执行中断时的 `failure` 标出动作索引、阶段及剩余未尝试的数量。候补表来自账本推算，`preview_verified_slots` 单独记录本次阵容变动以来预览确认过的名字。

DeepSeek 休整决策同时读取赛季干员特性、盟约激活人数及顶栏层数。层数来自本轮画面的 OCR，读数缺失表示未知。领袖回合超过准备预算且开战检查仍要求复核时，运行器停在休整期并记录 `held_before_ready`。

休整决策会收到商店等级、可负担的干员、升店后的余额、逐人基础射程和可操作朝向。领袖预测会列出阻挡位、能治疗它的干员及可攻击该位置的干员。购买失败时，日志中的 `upgrade_pending` 标出待重新决定的升级，`ready_review` 保留开战理由和当时的经济状态。

## 单模型对局和复盘

默认由同一模型从开局到结算决策。时间不足或重复纠错失败时，再向原模型请求开战或暂停。仅兼容测试使用 `--allow-ready-fallback`。检查 `decision_id`、`validation`、`action_request` 和 `action_receipt` 区分未提交、已提交及已确认的步骤。任何付费改变或合并后，按新状态确认后续目标。

- `inspect(kind="mechanisms", name="拜松")` 查询当前资料的普通和精锐形态。获得效果的预测与实收分开。多次触发、缺读或合并时看 `round_ledger.layer_audit` 的待核项。常规卡槽与基础返还来自 `assets/shop.json`，以当局价格和实收为准。
- `compare_lineup(state_rev, remove=["G1"], add=["拜松"])` 比较基础盟约、失去的效果、容量、阻挡和对空。`placement_options(state_rev, unit="空弦")` 返回四向及各路线的几何交集，可指定 `tile`、`facing`、`source_tile`。标成 `geometry_only` 的格位只能分析。DeepSeek 可在休整阶段用 `query` 展开。
- 标准模拟遇到 `supply` 时按 `kind`、`name` 和 `effect` 选取一项。动作 `choose_supply` 的 `slot` 填槽位，动作 `effect` 填名称。出现确认页后再核对一次已选卡。
- MCP 用 `record_plan(state_rev, model, plan)` 保存短计划。结算后先读取 `round_ledger`，再用 `record_reflection(run, model, note)` 写入证据回合 `evidence_round` 和 `situation/choice/observed/hypothesis/alternative/check` 六个文本字段。DeepSeek 自动调用同一套记账逻辑。相同版本、模式、等级和模型的历史才参与该模型检索。复盘假设只作参考。

从标准难度页逐级探索、生成本地离线清单、汇总各等级结果的示例见下方。第一条会操作前台游戏并调用配置好的 DeepSeek API。第二条和第三条离线运行。将 `$logs` 设为本批次 JSONL 路径列表。

```powershell
.\.venv\Scripts\python.exe -X utf8 deepseek_test.py --mode standard --level 1 --through 10 --budget 70
.\.venv\Scripts\python.exe -X utf8 autonomy_audit.py
.\.venv\Scripts\python.exe -X utf8 acceptance.py --ladder $logs
```

`--games` 是每个等级的局数。`--alternate-history` 在同级交替启用与关闭跨局检索。离线日志如需调用 API 配对回放，运行 `replay.py --history-pairs --limit 30 $logs`。每局每回合最多取首个有效决策点。仅比较是否展示历史，保留已记录的本局计划，单次对照无法排除模型随机性。

用 `scan_state(force=true)` 从同一帧得到商店、候补和棋盘。单区复查可用 `scan_bench`、`scan_board`。先展开商店，候补按从右向左编号。查看 `conflicts` 和每个字段的 `sources`，其中 `ledger` 表示来自历史操作，`unknown` 表示证据不足。扫描模型与类别表随 `sync_season.py` 的固定快照下载。可用 `inspect_operator` 核对场上身份，`inspect_enemy` 将本波预览与敌人资料关联。

| 单独提交给 apply 的动作 | 参数 | 结果核对 |
|---|---|---|
| resolve_equipment | 取消时省略 slot。替换时指定 slot、expected_unit、effect、expected_displaced_unit（被替换装备名） | 核对持有者、新装备、两件旧装备与确认按钮。弹窗关闭后实际穿戴效果仍需复核 |
| retreat | tile、expected_unit | 原格、部署余量、返回候补 |
| move / rotate | tile、expected_unit、facing，移动另填 destination | 撤下后重新部署，朝向来自手势 |
| swap_field | tile、expected_unit、destination、expected_displaced_unit | 需两个空候补位，按 steps 检查每一步 |
| use_strategy | effect、max_cost，按提示附 tile 或 slot 及 expected_unit | 对照 activation、费用、次数和目标 |
| use_item | effect 正式名、item_slot、tile、expected_unit | 先用 scan_items 核实物品，再核对效果 |

组合操作中断时查 `steps` 和 `recovery`。当出现 `effect_unconfirmed`，先核实余额、装备、候补和商店。主动策略需要逐一实测，变价指令、投机骰子的二次选择和信标的干员消耗仍待校准。装备查询示例为 `inspect(kind="equipment", name="转职球", paired="炎国短刀")`。变形同构体与配件需要在同一携带者身上，盟约映射仍需对应天赋栏验证。

每轮读取 `prepare_round` 的经济候选、覆盖和叠层，结合 `past_matches` 的同版本记录自行判断。部署已满时检查 `coverage.boss_moves`。沙漠普通镜头可操作 H1–H5、G1–G9，领袖镜头的已校准目标是 H5、B1 和 B2。普通策略在离开休整期时清空余额。「利滚利」允许跨轮继承，剩余至少 5 金时每回合额外获得 1 金。模型可以调整升级计划、解释留钱原因或放弃建议。复审沿用本局模型。

`suspend` 在休整商店保存，`resume` 在重连页面恢复并核对检查点，`finish` 从结算返回主页，`restart` 进入个人模拟难度页。每次都提供新 request_id。从难度页启动连续两局的命令如下。

```powershell
.\.venv\Scripts\python.exe -X utf8 deepseek_test.py --games 2 --budget 70
```

从上一局结算页开始额外加 `--from-settlement`，从个人模拟主页开始加 `--from-home`。运行中切出游戏将暂停后续输入。创建 `.local/STOP_AFTER_MATCH` 可在本局复盘结束后停止。创建 `.local/STOP` 可在下一次检查时停止，继续前移除该文件。用 `--resume` 和日志路径恢复当前对局。指定局数包含恢复的这一局。最后一局保留在结算页。

`acceptance.py` 接收一份或多份对局 JSONL，统计进入战斗、商店观察、复审、已确认操作与未完成回合。`diagnostics.by_operation` 区分已确认、输入前受阻、未执行的后续动作和结果待核，`diagnostics.slow_calls` 列出耗时至少 5 秒的调用。加 `--campaign` 可分开查看到达结算、全程无中断和全程无中断且无兜底开战的局数。`round_ledger` 中的 `pending_balance_changes` 记录余额已变而效果待核的操作。`refresh_charged_reobserve_shop` 表示已扣款，先复读商品。`replay.py` 同样接收 JSONL，默认本地复算经济机会。加 `--compare --limit 30` 时，会把带原始上下文的决策重新发给 DeepSeek 做对照。复审效果可比较同一局的 initial 和 review 输出。实机对照用 `--without guidance|memory|economy|review|history|layers|coverage` 每次关闭一项。验收口径见 [ROADMAP.md](ROADMAP.md)。

## 战斗反馈与本地看板

安装依赖并同步赛季后，双击 `Start-Dashboard.exe` 即可启动服务并打开浏览器。该启动器通过 [Windows 清单](launcher/Dashboard.manifest) 请求管理员权限，源码见 [Dashboard.cs](launcher/Dashboard.cs)。也可直接使用下方 Python 命令。

在项目目录运行 `.\.venv\Scripts\python.exe -X utf8 dashboard.py`，打开 [本地看板](http://127.0.0.1:8765/)。看板从 `.local` 读取 DeepSeek 对局和回合账本。点击回合可回放部署、决策、操作回执和耗时，点击干员可查看基础射程。路线下拉框展示资料库中的候选路线。旧日志缺失的回执和血条按未知处理。

看板仅监听本机。跟随最新对局时可请求暂停、继续或停止 DeepSeek 运行器。控制指令绑定本次启动，在下一次操作检查时生效。停止会结束自动操作，游戏仍由客户端运行。继续后将游戏切回前台。战斗和休整计时会继续。

- `--style normal` 默认由模型自主选择。`--style explore` 在选策略时展示同版本、模式、等级及模型的合格样本数，较少尝试的策略排在前面，按原编号点击。`--style experiment --focus "检验领袖战增加第二个输出位的代价"` 指定实验问题。恢复对局时从日志读取风格和实验问题。
- `prepare_round` 的 `previous_battle` 记录各波生命变化、歼敌计数、疑似离场与领袖血条序列。战斗观察的目标采样间隔是 1.5 秒，实际频率取决于观察调用。至少两次看到某格血条后，连续三个有其他血条的样本看不到它才记为疑似离场。遮挡、镜头变化和结算动画会影响识别。
- `field_operators` 给出干员当前记录的精锐状态、基础属性、技能、装备和相关盟约层数。`effect_layers` 配对记录动作前后能读到的数值。验收报告的 `paired_reads`、`paired_with_delta` 和 `paired_ms` 分别统计尝试次数、可计算差值的次数和两次识别的总耗时。差值可以为零。
- `coverage.variants[].boss_travel` 依据路线和移动速度估算单次经过的接触时间。停留、阻挡、阶段减伤和技能触发会改变实际伤害。固定领袖参考 `stationary_spots`。满员时用 `coverage.after_retreat` 和 `planning.projections[].additional_or_replace` 比较增加输出位和同格替换。撤退后须复读实际剩余名额。
- `compare_economy(state_rev, horizon=3)` 比较当前及后续两个回合的预算。可选 `options` 支持 `hold`、`upgrade`、`sell_upgrade` 加 `unit`、`refresh` 加 `count` 和 `buy` 加 `slot`。只计首项操作，后续假设无支出，价格、返还和收入以新画面为准。
- `past_matches` 附带证据、同领袖同策略的结果分布和相反结局样本。统计按局去重，复盘假设需用当前观察验证。对照组用 `--without history`。续局、人工干预或缺少自主决策证据的测试排除在新经验样本之外。
