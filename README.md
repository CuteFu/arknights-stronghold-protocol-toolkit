# Arknights Stronghold Protocol Toolkit

适用于明日方舟官方 PC 客户端当前「规程·序列 I」的单人极速模拟。MaaFramework 按窗口截图，RapidOCR 在本机识别 HUD 和商店，MCP 通过 stdio 返回 JSON。

```powershell
uv sync --locked --python 3.13 --index https://mirrors.aliyun.com/pypi/simple/
.\.venv\Scripts\python.exe -X utf8 server.py diagnose
.\.venv\Scripts\python.exe -X utf8 server.py observe
```

MCP 服务名为 `arknights-stronghold-protocol-mcp`。启动命令使用本目录 `.venv\Scripts\python.exe` 的绝对路径，参数为 `-X utf8` 和本目录 `server.py` 的绝对路径。重新启动 Codex 或开启新的会话后可使用 `diagnose`、`observe`、`inspect`、`apply`、`wait_for_change`、`stop`。

进入极速模拟后，在资源管理器中双击 `Start-Game-Input.cmd`，在 Windows 管理员确认中选择「是」，再切回游戏。Codex 调用 `start_input_session` 连接输入代理。重启 Codex、MCP 或 `live_test.py` 后，再调用同一工具即可连接原代理。代理绑定当前游戏窗口，只接受本机已认证的游戏输入。对局结束时调用 `end_input_session`（测试命令为 `live_test.py end`），关闭游戏窗口也会自动结束代理。更新输入代理本身或它加载的模板时，需要结束旧代理并重新启动一次。

`observe` 返回回合、生命、资金、部署余量、刷新与升级费用、四个商店卡槽。当前已标定休整期商店画面。资料库的地图点是候选坐标，已收录的卡牌只有首轮所见的三个干员，技能与敌人表尚待采集。`inspect(detail_text)` 可读取已经打开的详情文字，OCR 结果需要核对。

`apply` 接受语义动作。每笔购买需提供预期卡名与最高支出。动作逐项确认，歧义停止，`request_id` 防止同一进程内重发，进程重启后拒绝重复使用已记录的 ID。日志保存在 `.local/actions.jsonl`，记录开始与结束时间、整批耗时和各成功动作的耗时。

先在休整期且商店打开的画面运行 `window.py --toggle`，对比 `.local/probe.png` 和 `.local/probe-after.png`，确认开关动作确实改变游戏画面。如果看到 `foreground_not_game`，先切回游戏。如果已经在前台但游戏拒绝输入，查看任务管理器「详细信息 → 已提升」的 `Arknights.exe` 和 `ChatGPT.exe`，以确定是否由不同的权限级别导致。

`opening` 识别极速模拟的难度页、开局情报、策略页和自选编队页。先读取当前阶段及可用动作，再提交该阶段与新的请求 ID。策略卡和自选卡按屏幕从左到右、从上到下编号。游戏倒计时可能自动进入下一页。

`apply` 支持 `deploy` 和 `swap`。普通场地的坐标包括 H1–H5、G3、G4 和 G6。沙漠领袖场地有两个单独标定的候选格 B1、B2。传 `bench_slot`（从右向左，最右为 1）、`expected_unit`、`tile` 和 `facing`，换人另传 `expected_displaced_unit`。MCP 核对部署预览、目标格画面和剩余部署量，新增部署时余量应减一，换人时余量应相同。结果中的 `facing_source: input_gesture` 表示朝向来自执行的手势。若预览仍开着且校验失败，先在游戏界面取消预览并重新观察。部署容量以游戏显示的剩余量为准，「人事部文档」可把最大可部署人数变为 9。

`scout_wave` 操作右上角黄色敌情预览并读取本波敌人。若预览原本已打开，保留其打开状态。面板未能识别时用游戏截图复核。`inspect(kind="wave")` 仍可只读已打开的面板。

`prepare_round` 使用相邻 StrongholdAssistant 源码目录的路线、地形与干员射程估算飞行路线覆盖、可攻击领袖的站位及治疗范围。可传界面确认过的 `boss_id` 和 `placements`。工具用逻辑棋盘估算覆盖，领袖场地的点击坐标需要实机标定。每次 `ready` 都返回开战前检查，领袖回合遇到关键缺口会返回 `preflight_needs_review`。在有意继续的测试中用 `override_reason` 记录原因。

`round_ledger` 按回合返回购买项目、实际扣款、已记录的站位和未确认的扣款。等待或观察领袖战时，本地每隔约五秒采样我方生命、敌人计数和领袖血条估值。日志在 `.local/round-ledger.jsonl`。本地测试桥提供 `scout`、`prepare` 和 `ledger`，与对应 MCP 工具共用实现。
