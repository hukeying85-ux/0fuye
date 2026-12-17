# 台式机自愈：三层链路，一条都不用你动手（2026-12-03 实测诊断 + 落地）

> 目标：**台式机坏了自己修，修不好自己喊人，喊完自己留证据。**
> 本文记录 2026-12-03 那次「失联 3 小时」的完整诊断、三条自愈通道的设计与边界，
> 以及每一条的验证方法。自动通道不需要你在台式机上敲；若沙箱不在你的 tailnet，
> 第 6 节提供可选的一次性 Tailscale SSH bootstrap，需从你自己的终端发起。

---

## 0. 现场：2026-12-03 的失联（只读证据，全部可复查）

| 事实 | 值 | 出处 |
| --- | --- | --- |
| 台式机最后一次自己提交 | `21b6e7c`，15:20:18（北京） | `git log origin/arena/7a7d9004-0fuye` |
| 最后一次心跳 | `2026-12-03T14:22:11+08:00`，`poll_count 27` | `results/status/hub_heartbeat.json` |
| 最后一次 worker report | `15:20:17`，`state ran`，`queued 0` | `results/status/hub_mailbox.json` |
| 之前两条 deskfix 回执 | **`fail`：`panel DOWN \| boot task trigger 1 \| launched False`** | `hub/mailbox:outbox/20261203T070812-407a.json`、`...071729-2e2d.json` |
| 失联时长（当时） | 心跳 179 min / worker report 151 min / 台式机自己的提交 124 min | `python3 -m core.desk_watchdog check` |
| 无人应答的工单 | **6 条**：2 张 4K 壁纸（comfy scene）、1 个 comic、1 个 deskfix、1 个 comic、1 个 ping | `arena/7a7d9004-0fuye-jobs:inbox/*` 有请求、`hub/mailbox:outbox/*` 无回执 |
| 同一时刻的 CI | `desk zero-touch` 的取回执步骤卡在 `in_progress` 1 h 04 m，占着 concurrency group | `gh run list` |

结论：**不是显卡、不是网络、不是权限**。是「值守静默之后，没有任何一个角色负责发现它」。
`deskfix` 早在失联前就报了 `panel DOWN`，但那条回执没人读，也没有第二次尝试。

> 同一时间另一个会话修掉了 CI 那一半（`d02cbd0`：把取回执的等待从 40 min 压到 7 min、
> 失败不阻塞、并在找不到台式机时补排一次 `deskfix`）。本文补的是**机器自己那一半**和
> **发现与告警那一半**。

---

## 1. 三层自愈链路

```
┌─ 第一层：机器自己（不需要任何外部触发）────────────────────────────────────┐
│ CGMD-Hub-Watchdog   每 300 s，独立计划任务，wscript -> 隐藏 powershell      │
│   ├ poll-task     CGMD-Hub-Poll 不存在 / Disabled / 30 min 没跑过 -> 重注册、启用、启动 │
│   ├ watchdog-task 自愈任务自己不见了 -> 重新注册（自愈者自愈）              │
│   ├ poll-lock     被 kill 的轮询留下的 poll.lock -> 破锁                    │
│   ├ power         standby/hibernate-timeout-ac -> 0（** sleeping 的台式机 = 静默的台式机**）│
│   └ panel         127.0.0.1:18765 不答 -> arena-desk-panel -> launch_panel.ps1 -> server.py │
│ CGMD-Hub-Poll       每 60 s；每轮先读 desk_heal_request.json，再叫信箱 worker │
└────────────────────────────────────────────────────────────────────────────┘
┌─ 第二层：分支上的信（worker 坏了也送到）───────────────────────────────────┐
│ results/status/desk_heal_request.json   cgmd.desk.heal.v1   外部写，轮询器读 │
│ results/status/desk_heal_ack.json       cgmd.desk.healack.v1 台式机写，外部读 │
│ results/status/desk_selfheal.json       cgmd.desk.selfheal.v1 每次修完/变差就更新 │
└────────────────────────────────────────────────────────────────────────────┘
┌─ 第三层：机器外（台式机彻底没声时唯一还能动的人）──────────────────────────┐
│ core/desk_watchdog.py   check / heal / show，只读 git 引用，不需要登录台式机 │
│ .github/workflows/desk-watchdog.yml   每 15 min + 手动；派单、写信、推手机、留档 │
│ ntfy arena-beacon-95bc796a66   静默 >= 120 min 才喊，6 h 内最多喊一次       │
└────────────────────────────────────────────────────────────────────────────┘
```

三层的分工很清楚：

| 故障 | 谁能修 | 多久 |
| --- | --- | --- |
| 计划任务被删/被禁/从未运行 | 第一层 watchdog 任务 | ≤ 5 min |
| 机器睡着了 | 第一层（电源计划）+ 第三层（叫人） | 唤醒后 ≤ 5 min |
| 面板挂了 / 开机动画没了 | 第一层 + `deskfix` 工单 | ≤ 5 min |
| 信箱 worker 卡死（**它自己就是坏的那部分**） | 第二层：轮询器在叫 worker **之前**先读信 | ≤ 60 s |
| 轮询器整个死了 | 第一层的独立任务（不共锁、不共进程） | ≤ 5 min |
| 机器关机 / 蓝屏 / 断网 | 只有第三层能发现并喊人 | ≤ 15 min 发现 |

**第一层为什么必须是「另一个计划任务」**：一个不能启动的任务修不好任何事。
把自愈逻辑塞进 `CGMD-Hub-Poll` 自己里，等于让死人做心肺复苏。

---

## 2. 第二层：分支信（为什么不用信箱就够了）

信箱（`inbox/<id>.json`）要求**台式机的 worker 是活的**才能被读走。
2026-12-03 那次恰恰可能是 worker 卡死（最后一条日志停在 `deskfix` 之后），
所以另开一条**轮询器每轮必读**的文件通道：

```bash
# 外部（仓库令牌 / Actions）写入台式机正在轮询的那条分支
results/status/desk_heal_request.json
{
  "schema": "cgmd.desk.heal.v1",
  "id": "heal-20261203T093000",
  "requested_by": "github-actions",
  "reason": "verdict=down, silent 300 min, 6 unanswered job(s)",
  "actions": ["poll-task", "watchdog-task", "power-plan", "panel", "mailbox"],
  "evidence": { "heartbeat_at": "...", "desk_head": "74357ec" },
  "expires_minutes": 1440
}
```

台式机应答后：写 `desk_heal_ack.json`（`cgmd.desk.healack.v1`，带逐项 `checks`）、
**删除请求文件**、连同 `desk_selfheal.json` 一起提交推回。外部于是能看到两件事：
机器活了，以及它到底修了什么。

* 请求有 **60 min 冷却**：没人应答时不会每 15 min 往分支上堆一个提交；
* 每个动作都**幂等**：健康的项直接记 `ok`，不重复折腾；
* 通道二**不执行任意命令**：它只能触发上表那五件固定的事，没有 shell。

---

## 3. 第三层：`core/desk_watchdog.py`（只读 git，不需要登录台式机）

```bash
python3 -m core.desk_watchdog check            # 只读判定，1 行结论 + 未应答工单
python3 -m core.desk_watchdog check --json     # 同一份 JSON，给 CI 用
python3 -m core.desk_watchdog heal             # 派单 + 写信 + 喊手机 + 留档
python3 -m core.desk_watchdog show             # 读回上一次留档（hub/watchdog）
```

2026-12-03 的真实输出（就是本文第 0 节那张表）：

```text
desk DESKTOP-IEUDGS5 on arena/7a7d9004-0fuye @ 74357ec: stale (silent 127.4 min, 6 unanswered job(s))
  unanswered 20261203T071734-986f comfy queued 2026-12-03T07:17:34+00:00 on arena/7a7d9004-0fuye-jobs
  ...
```

### 3.1 判定规则（`classify`，纯函数，有单测）

| 信号 | 含义 | 阈值 |
| --- | --- | --- |
| `report_age_minutes` | worker report 多久没更新（状态变了才写） | ≤ 20 min = 活 |
| `desk_tip_age_minutes` | **带 `[desktop hub]` 标记的提交**多久没有 | ≤ 10 min = 活 |
| `heartbeat_age_minutes` | 心跳（空闲时最多 1 h 一次） | ≤ 75 min = 活 |
| 三者都旧 | 取**最新的那个**作为静默时长 | ≤ 240 min = `stale`，更久 = `down` |

两个坑写在代码注释里，也有单测守着：

1. **分支 tip 动了不等于机器活着**——部署、别的会话、甚至 watchdog 自己都会推提交。
   所以只认台式机自己的提交（消息尾缀 `[desktop hub]`）。
2. **心跳旧不等于机器死了**——部署会用分支里的旧副本覆盖 `hub_heartbeat.json`。
   所以三个信号取「最新的那个」，而不是任何一个单独说了算。

### 3.2 告警节流

`ntfy` 只在 `silent >= 120 min` 时喊，且 **6 h 内最多喊一次**（上次喊的时间记在
`hub/watchdog` 的报告里，所以换一台机器跑也不会重复轰炸）。
`stale` 且未过阈值 → 只派单不喊人。

### 3.3 权限边界

| 通道 | 谁能写 | 会话令牌 | Actions |
| --- | --- | --- | --- |
| `arena/<自己>-jobs:inbox/*` | 任何会话 | ✅ | ✅ |
| `hub/mailbox:outbox/*` | 只有台式机 | ❌ 403 | ❌（它只读） |
| `<台式机分支>:results/status/desk_heal_request.json` | 只有仓库令牌 | ❌ 403 | ✅ |
| `hub/watchdog:results/status/desk_watchdog.json` | 只有仓库令牌 | ❌ | ✅ |

会话跑 `heal` 时，写不动的通道会如实记成 `failed`/`skipped`，**已经排出去的工单不受影响**；
`--dry-run` 保证一个字都不写（有单测），并且退出 0 —— 它什么都没写，报 3 是假警报
（这条正是 dry run 自己抓出来的）。

### 3.4 「活着但没修好」也要接着修（`failed_repairs`）

2026-12-03 那两条 `deskfix` 回执是 `fail` —— **回执本身就是机器活着的证据**，
所以只看 liveness 会永远报 `alive`，而面板一直挂着。于是 `collect` 额外扫
`arena/*-jobs:inbox` 里的 `deskfix` 请求，去 `hub/mailbox:outbox` 和轮询 worker 的
peer ref 找回执；状态是 `fail`/`error` 就记进 `failed_repairs`，并且：

* `needs_heal()` 认为这仍是**待办**，但受 `retry_window`（默认 60 min，
  `CGMD_WATCHDOG_RETRY_WINDOW_MIN`）节流 —— 修不好的机器最多每小时被问一次；
* 重试工单会**带上当时那条 `branch`**（`args.branch`），否则等于把另一台机器修好；
* 只有 `deskfix` 算数：一张 4K 渲染失败的回执说明不了机器健康（有单测）。

---

## 4. 第一层：`Invoke-CgmdWatchdog.ps1` 的三个入口

```powershell
# 1) 计划任务 CGMD-Hub-Watchdog（每 300 s，AtLogOn + 重复触发，WakeToRun）
wscript.exe C:\cgmd\0fuye\skills\cgmd-hub\runner\CgmdWatchdog.vbs

# 2) 轮询器每 5 min 叫一次（-FromPoll：不碰面板、不碰电源，除非 -Force）
# 3) 收到分支信时全量修一次并回执
powershell -File Invoke-CgmdWatchdog.ps1 -Force -HealRequestPath ...\desk_heal_request.json -AckPath ...\desk_heal_ack.json
```

退出码：`0` 健康 / `6` 修好了东西 / `7` 还有修不好的 / `9` 自己崩了。
每一次检查都进 `state/watchdog-state.json` 与 `logs/watchdog-*.log`，
只有「修过东西」或「状态变了」才往 git 写 `results/status/desk_selfheal.json`
（10 min 节流，内容没变不重复提交）。

### 4.1 电源：这条最容易被忽略

```powershell
powercfg.exe /change standby-timeout-ac 0      # 插电永不睡眠
powercfg.exe /change hibernate-timeout-ac 0
powercfg.exe /change standby-timeout-dc 0
```

一台睡着的台式机 = 一台静默的台式机，而**机器外没有任何东西能把它叫醒**
（沙箱出网只放行 github/pypi/npm，Tailscale 与局域网都够不着）。
所以这条不是「优化」，是自愈链里唯一能预防静默的动作。
非管理员被拒时记 `warn` 而不是 `fail`：值守本身不能因为电源策略停摆。

### 4.2 面板：`panel DOWN` 从此带原因

旧版 `Restart-Panel` 只试两条路，失败就回一句 `panel did not come back on 18765 within 30 s`，
于是 2026-12-03 那两条 deskfix 回执除了「DOWN」什么也没说。现在按顺序试四条路，
**把每一条的结果都写进回执**（`detail.panel_attempts`）：

1. `arena-desk-panel` 计划任务 → 等 12×3 s；
2. `code/panel/launch_panel.ps1` → 再等；
3. 直接 `pythonw server.py --port 18765`（desk root 或 `code/panel`）；
4. `Get-NetTCPConnection` 列出 18765/8765 到底有没有人在听。

`deskfix` 工单现在还会**顺带跑一遍完整自愈**（`Invoke-CgmdWatchdog.ps1 -Force`），
回执里多一个 `detail.selfheal` 块：一个工单就能把任务、电源、面板、锁全修一遍。

---

## 5. 部署：代码怎么到台式机上（以及一个仍然存在的坑）

台式机每轮 `fetch + reset --hard origin/<它的分支>`，所以**部署 = 往那条分支推提交**。
`.github/workflows/desk-zero-touch.yml` 用仓库令牌替会话做这件事。

> ⚠️ **2026-12-03 仍然存在的坑**：该 workflow 的 `env.DESK_BRANCH` 写死成
> `arena/32cd826e-0fuye`，而台式机心跳里写的是 `arena/7a7d9004-0fuye`。
> 也就是说：**部署一直在推一条没人读的分支**，会话自己的代码从来没通过它上过机。
> 修法（一行）：把 `DESK_BRANCH` 改成运行时从心跳里读——
> `tools/desk.py` 的 `desk_state()["desk_branch"]` 已经会算了，
> `core/desk_watchdog.py collect()` 也用它。谁改这条 workflow，就顺手把它换掉。
> 在改好之前，让代码上机的可靠办法是**让台式机跟着你那条分支走**：
>
> ```bash
> python3 tools/desk.py run deskfix --timeout 900 --json '{"branch":"arena/<你的分支>"}'
> ```
>
> 这是 `deskfix` 早就支持的 `branch` 参数（写进 `cgmd_hub.local.json` + fetch/checkout/reset），
> 下一轮 60 s 生效，不需要碰键盘，也不需要仓库令牌。
> 工单必须派到**台式机正在扫的 ref** 上：它扫自己的 `<分支>-jobs`，
> 以及本仓库**所有** `arena/*-jobs` 分支（`Get-PeerRefs`），
> 所以任何会话都能派单，回执一律回到 `hub/mailbox`。

**2026-12-03 的实际结果**：`deskfix` 一共排了 9 条（含 CI 自动补排的 2 条
`re-arm from hukeying85-ux/0fuye@d02cbd0`），`hub/mailbox` 的回执停在 `48f5ab5`
（15:20 北京），此后**一条都没有**；`arena/7a7d9004-0fuye` 的 tip 也停在 `d02cbd0`。
也就是说：机器在 15:20 之后就不再应答任何工单，而派单通道本身是好的——
**缺的正是本文第一、二层**（机器自己发现并修）和**第三层**（机器外发现并喊人）。

---

## 6. 2026-12-15：轮询任务 Ready，mailbox 子进程退出码为空

- 15:48 北京时间，台式机 `DESKTOP-IEUDGS5` 仍轮询 `arena/4e1c3d5c-0fuye`，自愈提交 `6853a925`。`CGMD-Hub-Poll` 被 watchdog 重启，任务 `Ready`，结果 `0`；同一分钟日志仍是 `mailbox worker exit `，没有退出码。worker 报告停在 `2026-12-14 16:59:23+08:00`，年龄 `1,369.1` 分钟。`hub/mailbox` 仍 `d8599164`；已有的 `g000`、旧原片分块、新 Krea/Wan 工单没有回执。
- `81cde193` 已在当前分支改为直接启动 PowerShell worker，不复用 `last-run.cmd`，拒绝空退出码，并发布 stdout/stderr/超时诊断。后续补丁增加独立 watchdog 直接拉起 worker、进程去重、worker 文件锁、每小时刷新空闲 worker 证据，以及 Tailscale/本机一次性 bootstrap。代码在当前分支；**未部署到台式机，不能算自愈成功**。
- 远程后来还出现了 `mailbox process already running (pid 0)` 和 `mailbox-call.log` 共享冲突。当前补丁用精确 `-File Invoke-CgmdMailbox.ps1` 识别进程、报告真实 PID/父 PID/运行时长，只终止明确超过 120 分钟的旧进程；诊断读取改为共享读、逐文件容错，不能再让轮询中断。peer 扫描改为按仓库缓存 ref、只抓变更、浅层且限制 blob、Git stdout/stderr 分离；一次性恢复直接取已有 `g000`，不扫全部 peer、不排自测单。
- 沙箱没有 Tailscale CLI、daemon、socket 或 tailnet 路由；Tailscale connector 返回 `unsupported`。历史地址 `100.84.137.117`、`100.109.207.34`、`192.168.1.109`、`192.168.110.226`、`172.20.32.1`、`172.17.240.1` 的 `22/3389/8765` 全部超时。不能据此断言台式机离线；Git 心跳仍活跃。不要覆盖另一条台式机分支的历史；当前分支与桌面 tip 直接合并有六处冲突。

### 如果你有 Tailscale SSH 的本机入口

在**你自己的、已加入同一 tailnet 的终端**上运行（不是 Arena 沙箱）：

```powershell
tailscale ssh Administrator@100.84.137.117
```

如果该地址不可达，可用历史备用 `100.109.207.34`；不要在聊天里提供密码或 token。进入台式机 PowerShell 后，一行一条运行：

```powershell
git -C C:\cgmd\0fuye fetch --quiet --no-tags origin "+refs/heads/arena/90e5f729-0fuye:refs/remotes/origin/arena/90e5f729-0fuye"
git -C C:\cgmd\0fuye show origin/arena/90e5f729-0fuye:skills/cgmd-hub/runner/Recover-CgmdMailbox.ps1 | Set-Content -Encoding Ascii "$env:TEMP\Recover-CgmdMailbox.ps1"
powershell -NoProfile -ExecutionPolicy Bypass -File "$env:TEMP\Recover-CgmdMailbox.ps1"
```

脚本从目标分支取最新 worker 到临时目录，使用现有本机配置/状态，只处理已有 `g000`，不新排单、不强推、不覆盖其他分支。它验证 `g000` 是切到 `arena/90e5f729-0fuye` 的 `deskfix`；最多跑 60 个周期，发现已有回执就停。新回执除了配置里的分支，还会记录 Git `HEAD` 实际所在分支；若 checkout 失败，不会 reset 当前分支。若 `g000` 已被台式机正常处理，脚本会直接打印回执。成功判断仍要看 `hub/mailbox` 回执、目标分支和新的 worker 报告；任务 `Ready` 或 Git 心跳都不算 mailbox 恢复。

如果你只有台式机的 **CMD**，下面三行也能运行（CMD 调用 Windows 自带 `powershell.exe`；若 PowerShell 被系统禁用，当前 worker 不能执行）：

```bat
git -C C:\cgmd\0fuye fetch --quiet --no-tags origin "+refs/heads/arena/90e5f729-0fuye:refs/remotes/origin/arena/90e5f729-0fuye"
git -C C:\cgmd\0fuye show origin/arena/90e5f729-0fuye:skills/cgmd-hub/runner/Recover-CgmdMailbox.ps1 > "%TEMP%\Recover-CgmdMailbox.ps1"
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%TEMP%\Recover-CgmdMailbox.ps1"
```

---

## 6. 怎么验证（全离线，2 s）

```bash
PYTHONPATH=.:code/cgmd:code/federation MPLBACKEND=Agg python -m pytest \
    tests/test_desk_watchdog.py tests/test_desk_selfheal.py -q     # 48 条，约 3 s
```

* `test_desk_watchdog.py`（31 条）：判定纯函数、告警节流、重试窗口、报告与信件的 schema、
  **真 git 远端**上的发现/未应答工单/三处回执去重（信箱 ref、peer ref、队列 ref 自身）、
  两条通道的派发与 403 兜底、`--dry-run` 一字不写且退出 0、
  `fail` 回执既算活着也算待办、渲染失败不算机器坏、以及「只准用标准库」。
* `test_desk_selfheal.py`（17 条）：新脚本存在且纯 ASCII、PowerShell 与 Python 两侧的
  schema 字符串一致、五种修复都在、轮询器**先自愈再叫 worker**（顺序断言）、
  注册器带 `AtLogOn`/`WakeToRun`/3650 天重复、`Restart-Panel` 必须留下原因、
  workflow 的触发器/权限/不碰 shell/不推分支。

真机验证（等台式机回来之后）：

```bash
python3 -m core.desk_watchdog check          # 期望 alive，unanswered 归零
python3 -m core.desk_watchdog show           # 读回 hub/watchdog 的留档
git show origin/<台式机分支>:results/status/desk_selfheal.json   # 它自己修了什么
```

---

## 7. 边界（别误解这套东西能做什么）

| 做得到 | 做不到 |
| --- | --- |
| 计划任务被删/被禁/从未运行 → 5 min 内恢复 | 机器关机、蓝屏、断网 → 只能发现 + 喊人 |
| 机器睡了 → 电源计划改完，下次醒来就不再睡 | 已经睡着的机器 → 没有任何远程手段唤醒（除非另有 WoL） |
| worker 卡死 → 轮询器绕开它读信 | 轮询器**正在跑一个 1.5 h 的生产段** → 不会杀它（`.cpt` 可续，杀了反而丢进度） |
| 面板挂 → 四条路依次试，回执带原因 | 显卡驱动掉了 → 自检会报，但要人上去看 |
| 6 h 内最多喊一次手机 | 喊了之后没人理 → 依然没人理（这是人的部分） |

一句话：**这套链路把「发现」和「能自动修的部分」做到全自动，把「修不了的」压缩成一条带证据的手机告警。**