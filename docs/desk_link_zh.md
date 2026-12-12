# 台式机固定打通方式

一句话：**台式机只认一个分支，只收一种工单，只用三个命令。**

## 三个命令

```bash
python3 tools/desk.py doctor            # 台式机在哪、活没活（只信它自己的提交）
python3 tools/desk.py run ping          # 派活：排队 + 等回执
python3 tools/desk.py run <kind> --json '{...}' --timeout 1800   # 派真正的活
```

`run` 从**任何分支**都能用：工单写在自己分支的 `arena/<分支>-jobs` 上，
台式机每 60 秒扫所有 `arena/*` 分支收单，回执写 `hub/mailbox`。分支名不影响收单。

## 固定的三件事（不许再变）

1. **分支 pinned**：`DESKTOP-IEUDGS5` 只轮询 `arena/4dd6f102-0fuye`。
   任何会话不得用 `deskfix branch=...` 搬走它——搬分支是之前所有混乱的根。
   部署走 `desk-zero-touch` 工作流（仓库 token 可写该分支，会话推自己的分支就行）。
2. **活没活只看三样**：心跳（≤75 分钟）、worker 报告（≤75 分钟）、
   台式机自己的提交（带 `[desktop hub]`，≤75 分钟）。
   分支头新鲜**不算**——谁 push 它都动，2026-12-05 因此把睡了 7 小时的机器报成 alive。
3. **找分支看自愈报告**：心跳文件会被合并拷贝到每个分支，只有
   `results/status/desk_selfheal.json` 里的 `branch` + `generated_at` 是准的。
   `doctor` 已经按这个规则找，`desk_branch` 即台式机真身所在。

## 台式机睡了怎么办（runbook）

1. `doctor` 报 `alive: false`，先 `run` 照常排队——单子在邮箱里等着，醒了就跑，不丢。
2. 跑一次自愈（只排一个 deskfix + 放一个 heal 请求 + 必要时给手机发通知）：
   ```bash
   python3 -m core.desk_watchdog heal
   ```
   不要重复排：已有 deskfix 在等就不再加。
3. 如果 10 分钟还没醒：**机器是真关机/休眠了，网线另一头叫不醒，只能按电源**。
   醒来登录后 60 秒内自动恢复轮询，排队的单子接着跑，不需要人再点什么。

## 机器上的一次性设置（只做一次，之后不用管）

- 两个定时任务都要在：`CGMD-Hub-Poll`（60 秒）、`CGMD-Hub-Watchdog`（5 分钟），
  都有 `WakeToRun` + `AtLogOn`，睡了能被定时器唤醒、重启登录后接着跑。
  （watchdog 会自己补注册，缺了也会修。）
- 电源：watchdog 每小时把交流/休眠超时设为从不。**但这要求机器开着且登录着**：
  任务是 Interactive 类型，停在登录界面时不跑——所以这台机器需要**自动登录 + 不关机**。
- 面板 `:18765` 只是本机看的，沙箱连不上是正常的，不影响 git 邮箱通道。

## 开机了但一条 `ping` 都没回：先查"在不在轮询"

2026-12-07 的事实：机器被开机，`doctor` 仍显示 `alive false`、心跳停在 46 小时前、分支头一动没动。
原因不在网络，也不在 GitHub —— 轮询计划任务 `CGMD-Hub-Poll` 是 **logon type = Interactive**：
它只在**有人登录桌面之后**才启动。停在登录界面（或显示器花屏、根本登不进去）时，机器开着也不会轮询。

判断顺序（由便宜到贵）：

1. `python3 tools/desk.py doctor` —— `heartbeat_age_minutes` 是不是还在涨、`desk_head` 是不是没动。
2. 看桌面那台：任务计划里 `CGMD-Hub-Poll` 的"上次运行时间"是不是空的 / 状态"就绪"但从未跑过。
3. 若确实是"没登录"：在机器上跑一次下面这条，把轮询改成 **S4U + 开机触发**，从此开机就轮询，不需要有人登录：

```
cd C:\cgmd\0fuye
git fetch origin arena/4dd6f102-0fuye
git reset --hard FETCH_HEAD
powershell -NoProfile -ExecutionPolicy Bypass -File .\skills\cgmd-hub\runner\Register-CgmdHubTask.ps1 -RunWithoutLogon -SkipFirstRun
```

**一行一条，不要用 `;`**（cmd 里 `;` 不是分隔符，会把 `;` 当成参数传给 git）。要替换掉本机改动时才加 `git stash -u` 一条。
S4U 需要管理员 PowerShell；注册失败会自动退回 Interactive（老任务不会被先删掉，`-Force` 一次替换），日志 `skills\cgmd-hub\logs\register-*.log` 里能看到 `poll runs as: 机器名\用户` 和最终用的 logon type。

`-RunWithoutLogon` 只换这台机器的计划任务，默认行为（Interactive）不变；代价是 S4U 任务看不到
用户登录会话里的凭据管理器和映射盘，git 若靠凭据管理器取 token，要先确认 `C:\cgmd\0fuye` 的 remote 能免交互推（常用做法：token 写在 remote URL 或 credential store 文件里）。

## 证据链（排查时看这些，不用猜）

| 看什么 | 在哪 | 说明 |
|---|---|---|
| 台式机真身分支 | `doctor` 的 `desk_branch` | 自愈报告指认的 |
| 活没活 | `doctor` 的 `alive` / 三个 age | 全超 75 分钟 = 睡了 |
| 单子回来了没 | `python3 tools/desk.py show <job-id>` | 回执在 `hub/mailbox` |
| 自愈历史 | `hub/watchdog` 的 `desk_watchdog.json` | `... watchdog show` |
| 台式机修了啥 | 分支上 `desk_selfheal.json` | `repaired` 非空 = 动过手 |
