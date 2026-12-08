---
name: desk-wake-on-demand
description: 断联或重启之后，一条命令把笔记本重新接回 git 信箱轮询环路（S4U 开机即跑、免登录），并关掉旧 Arena Desk 的开机自启。用户说「唤醒笔记本」「断联了」「重新连上 Arena」时用。
---

# 一键唤醒笔记本（断联 / 重启后）

## 为什么需要它

2026-12-07 那次「台式机开机了但一条 ping 都没回」的根因不是网络：
`CGMD-Hub-Poll` 是 **Interactive** 类型的计划任务，只在**有人登录桌面之后**才启动。
停在登录界面（或显示器花屏登不进去）时，机器开着也不会轮询。

所以唤醒脚本做的事，本质只有一件：**把轮询从「登录后」改成「开机就」**（S4U + AtStartup），
再把 clone 拉回固定分支、顺手补电源设置。全部幂等，重复跑不会坏。

## 怎么跑

```powershell
# 1) 只看不改（安全，随时可跑）
powershell -NoProfile -ExecutionPolicy Bypass -File arena-desk\scripts\wake_laptop.ps1 -Status

# 2) 真唤醒：拉分支 + 重注册两个计划任务 + 电源设置为「AC 永不睡 / 合盖不操作」
powershell -NoProfile -ExecutionPolicy Bypass -File arena-desk\scripts\wake_laptop.ps1

# 3) 关掉旧 Arena Desk 的三处开机自启（注册表 Run / 启动文件夹 / ArenaDesk 计划任务）
powershell -NoProfile -ExecutionPolicy Bypass -File arena-desk\scripts\wake_laptop.ps1 -DisableOldAutostart

# 4) 醒来顺手验一单
powershell -NoProfile -ExecutionPolicy Bypass -File arena-desk\scripts\wake_laptop.ps1 -Job 20261208T080228-adce
```

Linux / WSL / macOS 侧只需要 client 能力（探活 + 派单）：

```bash
bash arena-desk/scripts/wake_laptop.sh --status
bash arena-desk/scripts/wake_laptop.sh --wake      # 只做 git 同步 + doctor，不碰计划任务
```

## 它到底改了哪几处（可逐条核对）

| 位置 | 改成什么 | 为什么 |
|---|---|---|
| 计划任务 `CGMD-Hub-Poll` | `-RunWithoutLogon`（S4U）+ AtStartup，60 s | 开机就跑，不需要有人登录 |
| 计划任务 `CGMD-Hub-Watchdog` | 每 5 分钟守护，任务被禁用会自动补回 | 只停 poll 没用 |
| 电源（AC） | 待机/休眠=从不，合盖=无操作，屏幕 15 min | 合盖还要继续轮询 |
| clone | `fetch` + `checkout -B <pinned> origin/<pinned>` | 分支被搬走过就搬回来 |
| 旧自启 | HKCU/HKLM Run、两个 Startup 文件夹、`ArenaDesk*` 计划任务 | 新工作台故意不自启 |

`git reset --hard` 只有在 `-Force` 或者工作区干净时才会发生；脏工作区会先 `stash -u` 并打印出来。

## 它**不会**做的事

- 不会删任何文件，不会改 `hub/mailbox` 上的任何东西。
- 不会注册新工作台（`arena-desk/workbench.py`）的开机自启——按你的要求，它按需启动。
- 不会把单 worker 铁律搞乱：同一固定分支上只允许一台机器轮询（两台同时跑会抢单 + 互盖证据）。

## 验收（三证据，全超 75 分钟才算睡了）

```bash
python3 tools/desk.py doctor     # heartbeat / worker_report / desk_commit 三个 age
```

- `alive: true` → 通了。
- `alive: false` 但 `worker_report` 新鲜 → 说明 worker 活着、只是心跳没写，照常派单即可。
- 三个都老 → 照常排队（单子在邮箱里等，醒了就跑，不丢），再看 `docs/DESK-WAKE-zh.md` 的处置顺序。
