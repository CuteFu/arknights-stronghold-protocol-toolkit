<p align="center">
  <img src="assets/stronghold-toolkit.png" width="148" alt="卫戍协议工具包标志，青色侧边的橙色棋子与鼠标指针">
</p>

<h1 align="center">Arknights Stronghold Protocol Toolkit</h1>

<p align="center"><strong>让一个模型从选边打到结算，复盘每一笔花费和每一次部署。</strong></p>

<p align="center">
  <img alt="Windows PC" src="https://img.shields.io/badge/Windows-PC-1676C4?style=flat-square">
  <img alt="Python 3.11–3.13" src="https://img.shields.io/badge/Python-3.11%E2%80%933.13-3776AB?style=flat-square">
  <a href="#接入-mcp"><img alt="MCP stdio" src="https://img.shields.io/badge/MCP-stdio-087F75?style=flat-square"></a>
  <a href="skills/arknights-stronghold-protocol/SKILL.md"><img alt="Codex Skill" src="https://img.shields.io/badge/Codex-Skill-272D35?style=flat-square"></a>
  <a href="#用-deepseek-跑一局"><img alt="DeepSeek Flash" src="https://img.shields.io/badge/DeepSeek-Flash-426BEB?style=flat-square"></a>
  <a href="LICENSE"><img alt="MIT License" src="https://img.shields.io/badge/License-MIT-F56518?style=flat-square"></a>
</p>

<p align="center">
  <a href="#功能一览">功能一览</a> · <a href="#快速开始">快速开始</a> · <a href="#打开对局看板">对局看板</a> · <a href="GUIDE.md">操作手册</a> · <a href="AUTONOMY_RESULTS.md">实测记录</a> · <a href="#参考与致谢">参考与致谢</a>
</p>

《明日方舟》**卫戍协议**的单人模拟工具包，适用于官方 Windows PC 客户端。支持**极速模拟**和**标准模拟（规程等级 1–10）**。可以让 DeepSeek 直接跑一局，也可以通过本地 MCP 服务把游戏交给 Codex 等客户端。

## 模型怎样玩一局

假设商店里有拜松，蓝门前的 G1 还空着。用通用 Computer Use 操作时，模型需要在截图上找卡、定位候补、拖到目标格、划出朝向，再看一遍画面确认结果。接入工具包后，模型可以一次给出两步计划。

> 买下拜松，最多花 2 金。把他放到 G1，朝右。

工具包在本机识别画面，把卡名、价格、候补和可用格位整理成 JSON。模型决定买谁、放哪、朝哪。程序按游戏窗口计算坐标，执行鼠标操作，逐步核对结果。**如果购买成功但部署中断，回执会告诉模型已完成哪一步**，下一次决策可以从新的局面继续。

<details>
<summary>查看这两步对应的 MCP 请求示例</summary>

下面是 `apply` 的参数示例。假设本轮商店第 2 格是拜松，买入后他在最右侧候补位，G1 可用。实际调用时，使用最新观察返回的 `state_rev`、当前卡槽和本次独有的 `request_id`。

```json
{
  "request_id": "example-r01-bison-01",
  "state_rev": 42,
  "actions": [
    {"op": "buy", "slot": 2, "expected_unit": "拜松", "max_cost": 2},
    {"op": "deploy", "bench_slot": 1, "expected_unit": "拜松", "tile": "G1", "facing": "east"}
  ]
}
```

</details>

## 功能一览

| 对局阶段 | 工具包提供什么 | 主要入口 |
| --- | --- | --- |
| 开局 | 核对难度，读取领袖和盟约，按策略名称滚动、核对详情，完成自选编队 | `opening` · `strategy_catalog` · `select_strategy` |
| 观察 | 读取生命、回合、金币、商店等级、卡价、部署余量，识别候补和场上干员 | `observe` · `scan_state` |
| 经营 | 购买、刷新、出售候补、升级商店，比较不同选择对未来三轮预算的影响 | `compare_economy` · `prepare_round` · `apply` |
| 敌情 | 点开黄色箭头查看本波敌人，查询飞行类型、领袖和候选路线 | `scout_wave` · `inspect_enemy` · `get_round_routes` |
| 布阵 | 对比换人前后的阻挡、对空和治疗，按格位与朝向估算射程，执行部署、撤退、移动、转向和换位 | `compare_lineup` · `placement_options` · `apply` |
| 策略与道具 | 查询干员机制、装备和配件，读取背包，处理补给及已支持的主动效果 | `inspect` · `scan_items` · `apply` |
| 战斗分析 | 对照生命变化、歼敌数、领袖血条曲线和干员血条采样，检查路线缺口、治疗覆盖与疑似离场 | `prepare_round` · `combat_analysis.py` |
| 对局看板 | 按回合查看部署、候选路线、干员射程、模型决策和操作回执，控制正在运行的 DeepSeek 对局 | `Start-Dashboard.exe` · `dashboard.py` |
| 复盘 | 查看每轮收支、决策、操作回执和耗时，检索相同版本、模式、等级和模型的历史对局 | `round_ledger` · `past_matches` · `replay.py` |

路线和射程按赛季资料估算。部分地图的格位仍需通过部署预览核实，个别主动策略和道具的二次选择还在校准。具体覆盖范围见[操作手册](GUIDE.md)和[实机验证记录](AUTONOMY_RESULTS.md)。

## 快速开始

准备 Windows、Git、[uv](https://docs.astral.sh/uv/getting-started/installation/) 和明日方舟 PC 客户端。以下命令在 PowerShell 中运行。项目支持 Python 3.11–3.13，示例使用 3.13。

```powershell
git clone https://github.com/CuteFu/arknights-stronghold-protocol-toolkit.git
cd arknights-stronghold-protocol-toolkit
uv sync --locked --python 3.13 --index https://mirrors.aliyun.com/pypi/simple/
.\.venv\Scripts\python.exe -X utf8 sync_season.py
```

同步脚本按 [assets/current.json](assets/current.json) 指定的版本下载赛季资料和识别模型，校验后保存在 `.local/seasons/`。游戏版本更新后，先检查仓库里的赛季版本。

打开游戏，进入 **卫戍协议 → 个人模拟 → 难度选择**，运行窗口检查。

```powershell
.\.venv\Scripts\python.exe -X utf8 server.py diagnose
```

需要执行游戏操作时，双击项目目录里的 `Start-Game-Input.cmd`，确认一次 Windows 管理员提示。输入代理绑定当前游戏窗口。启动下方任一流程后，**把游戏切回前台，并留出鼠标**。切出窗口会暂停后续输入，游戏内倒计时仍会继续。

### 用 DeepSeek 跑一局

运行器使用 DeepSeek API，会将整理后的局面和决策上下文发送给模型。已设置 `DEEPSEEK_API_KEY` 的用户可以直接运行。首次使用时，在当前 PowerShell 窗口按提示输入 [DeepSeek API 密钥](https://api-docs.deepseek.com/zh-cn/)。

```powershell
if (-not $env:DEEPSEEK_API_KEY) {
    $key = Read-Host "DeepSeek API Key" -AsSecureString
    $env:DEEPSEEK_API_KEY = [System.Net.NetworkCredential]::new("", $key).Password
}
.\.venv\Scripts\python.exe -X utf8 deepseek_test.py --mode speed --budget 70
```

这条命令从难度页开始一局极速模拟。`--budget 70` 是每轮准备阶段的目标秒数。想尝试标准模拟，可换用下面的命令，并把 `--level` 改为已解锁的 1–10 级。

```powershell
.\.venv\Scripts\python.exe -X utf8 deepseek_test.py --mode standard --level 1 --budget 70
```

从个人模拟主页开始可加 `--from-home`，从结算页开始加 `--from-settlement`。连续测试、断点恢复和逐级测试见[单模型对局和复盘](GUIDE.md#单模型对局和复盘)。

### 接入 MCP

以 Codex 为例，把以下内容加入 `~/.codex/config.toml`，将两处 `D:/Games/arknights-stronghold-protocol-toolkit` 换成实际项目路径。其他支持 stdio 的客户端可复用相同的启动命令和参数。

```toml
[mcp_servers.arknights-stronghold-protocol-mcp]
command = "D:/Games/arknights-stronghold-protocol-toolkit/.venv/Scripts/python.exe"
args = ["-X", "utf8", "D:/Games/arknights-stronghold-protocol-toolkit/server.py"]
```

将 [Skill 目录](skills/arknights-stronghold-protocol) 复制到 `~/.codex/skills/`，自定义了 `CODEX_HOME` 时复制到其下的 `skills/`。重新启动客户端，开启新会话后可以这样说。

> 使用 arknights-stronghold-protocol 技能，先诊断游戏窗口，连接输入代理，从难度选择页打一局单人极速模拟。每回合先查敌情，结算后列出每轮花费、部署变化和最后一波的防守缺口。

想先检查连接，可以只调用 `diagnose()`。进入休整期后，调用 `observe()` 即可查看结构化局面。服务名、模式参数和工具调用顺序见 [Codex Skill](skills/arknights-stronghold-protocol/SKILL.md)。

## 打开对局看板

完成依赖安装和赛季同步后，双击项目根目录的 `Start-Dashboard.exe`，确认 Windows 管理员提示。启动器会打开 [本机看板](http://127.0.0.1:8765/)。看板和游戏输入代理分别启动，回看已有日志只需打开看板。

也可以在普通 PowerShell 窗口运行以下命令，再访问上面的地址。按 `Ctrl+C` 结束此服务。

```powershell
.\.venv\Scripts\python.exe -X utf8 dashboard.py
```

1. 选择一局 DeepSeek 记录，点击回合切换到当时的棋盘。首次使用时，运行一局后就能看到数据。
2. 点击干员查看基础射程，切换候选路线，核对领袖经过时有几名干员能打到。右侧列出当时的决策、操作回执和耗时。
3. 跟随正在运行的对局时，可请求暂停、继续或停止。控制在下一次操作检查时生效，暂停期间游戏内计时仍会继续。

看板只监听本机回环地址，从 `.local/` 读取日志。战斗采样可能受遮挡影响，血条消失只标记为疑似离场。详见[战斗反馈与本地看板](GUIDE.md#战斗反馈与本地看板)。

## 停止与复盘

- **停止操作**　MCP 客户端调用 `stop()` 中断当前批次，结束控制时调用 `end_input_session()`。DeepSeek 运行期间可在另一个终端从项目根目录运行 `New-Item .local/STOP -ItemType File -Force`，程序会在下一次检查时停止。下次启动前移除该标记。
- **查看回执**　`.local/deepseek-*.jsonl` 保存单局决策，`.local/actions.jsonl` 记录实际执行，`.local/round-ledger.jsonl` 按回合记账。分享问题时可附上脱敏后的回合号和 `request_id`。
- **分析最近一局**　在有对局日志后运行以下命令，可查看进入战斗的耗时、受阻动作和慢调用，再离线复算经济选择。

```powershell
$log = Get-ChildItem .local/deepseek-*.jsonl | Sort-Object LastWriteTime -Descending | Select-Object -First 1
.\.venv\Scripts\python.exe -X utf8 acceptance.py $log.FullName
.\.venv\Scripts\python.exe -X utf8 replay.py $log.FullName
```

## 实测与开发进度

一轮 DeepSeek Flash 测试记录了 **14 局、158 个回合、3 局通关**，其中包含调试后继续的对局。标准模拟 1–10 级均有实测记录。末局极速模拟的 9 个回合平均用时 **36.36 秒**，最慢 **62.70 秒**，最终止步领袖战。这里统计的是从休整到进入战斗的时间，样本来自单人模式。

[逐局实测与局限](AUTONOMY_RESULTS.md) · [单模型决策计划](MODEL_AUTONOMY_PLAN.md) · [功能与验收记录](ROADMAP.md) · [战斗反馈与本地看板](GUIDE.md#战斗反馈与本地看板)

## 参考与致谢

| 项目 | 用途 |
| --- | --- |
| [明日方舟](https://ak.hypergryph.com/) · [PRTS](https://prts.wiki/w/卫戍协议·规程/战场一览) | 游戏、模式与战场资料 |
| [StrongholdAssistant](https://github.com/LBEILC/StrongholdAssistant/tree/384be580bb034b7db8b96c729880fc2db2e02f92/data) · [ArknightsGameData](https://github.com/Kengxxiao/ArknightsGameData) | 赛季快照、干员、敌人、路线、识别模型和商店规则 |
| [MaaFramework](https://github.com/MaaXYZ/MaaFramework) · [RapidOCR](https://github.com/RapidAI/RapidOCR) · [ONNX Runtime](https://onnxruntime.ai/) | 窗口截图、本地文字和图像识别 |
| [MCP Python SDK](https://github.com/modelcontextprotocol/python-sdk) · [Codex MCP](https://developers.openai.com/codex/mcp/) · [DeepSeek API](https://api-docs.deepseek.com/zh-cn/) | 工具服务、客户端配置与模型调用 |

## 许可证

本项目原创代码与文档采用 [MIT License](LICENSE)，版权归 CuteFu 所有。

本项目为玩家自制工具。明日方舟的名称、角色、美术、游戏画面及由此提取的识别素材归各自权利人所有。第三方程序、数据及模型沿用各自许可。StrongholdAssistant 的源代码许可与上游署名见 [Apache-2.0](https://github.com/LBEILC/StrongholdAssistant/blob/384be580bb034b7db8b96c729880fc2db2e02f92/LICENSE) 和 [NOTICE](https://github.com/LBEILC/StrongholdAssistant/blob/384be580bb034b7db8b96c729880fc2db2e02f92/NOTICE)。
