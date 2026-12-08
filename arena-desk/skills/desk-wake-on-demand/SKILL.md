---
name: desk-wake-on-demand
description: 一条命令唤醒台式机（Wake-on-LAN + 心跳证据），并停用旧 Arena Desk 的开机自启。用户说「唤醒台式机」「台式机睡了」「把旧工作台自启关掉」时用。
---

# 一键唤醒台式机

## 先分清两个不同的「睡」

| 情况 | 表现 | 能不能一键唤醒 |
|---|---|---|
| 睡眠 (S3) / 休眠 (S4) | 心跳停、分支不动，网卡仍在等魔术包 | **能**，前提是网卡开了 WOL |
| 关机 (S5) 且 WOL 关 | 同上 | **不能**，只能按电源 |
| 开机但停在登录界面 | 心跳停，但 16:29 的实测证明这台机器的任务是「定时触发器」，**登录界面也会跑** | 不需要唤醒，检查任务即可 |
| 两个轮询任务同时跑 | 心跳忽快忽慢、同一单被答两次 | 不是唤醒问题，见下面的「多 worker」 |

2026-12-08 的实测：`CGMD-Hub-Poll` 的触发器是 `MSFT_TaskTimeTrigger` + `MSFT_TaskLogonTrigger`，
所以**不需要有人登录**也会每 60 秒跑一次。这一条推翻了 12-07 的猜测，写在这里避免再走回头路。

## 怎么跑

```powershell
# 1) 只看不改：活着吗、MAC 知不知道、同网段是否可见
powershell -File arena-desk\scripts\wake_desktop.ps1 -Action status

# 2) 真唤醒：发魔术包 -> 等心跳变新鲜 -> 醒了自动派一单 ping 留证据
powershell -File arena-desk\scripts\wake_desktop.ps1 -Action wake -Mac 04-D9-8F-2C-11-AE

# 3) 只看这次会打哪儿（不发包）
powershell -File arena-desk\scripts\wake_desktop.ps1 -Action test -Mac 04-D9-8F-2C-11-AE

# 4) 关掉旧 Arena Desk 的开机自启（注册表 Run / 启动文件夹 / 计划任务）
powershell -File arena-desk\scripts\wake_desktop.ps1 -DisableOldDesk -Action status

# 5) 醒着但不听话：排一单 deskfix + 一单 ping
powershell -File arena-desk\scripts\wake_desktop.ps1 -Action heal
```

MAC 只需要给一次，之后记在 `arena-desk/data/desk-wake.json`。
在台式机本机跑 `getmac /v` 就能拿到；也可以给 `-Ip 192.168.110.226` 让它从 ARP 表里找。

## 它到底改了哪几处（可逐条核对）

| 位置 | 改成什么 | 为什么 |
|---|---|---|
| 计划任务 `CGMD-Hub-Poll` | `-RunWithoutLogon`（S4U）+ AtStartup，60 s | 开机就跑，不需要有人登录 |
| 计划任务 `CGMD-Hub-Watchdog` | 每 5 分钟守护，任务被禁用会自动补回 | 只停 poll 没用 |
| 旧自启 | HKCU/HKLM Run、两个 Startup 文件夹、`ArenaDesk*` 计划任务 | 新工作台故意不自启 |
| 电源（在台式机上跑 `-Action sleep`） | 待机/休眠=从不，合盖=无操作 | 合盖也要继续轮询 |

`git reset --hard` 只有在 `-Force` 或者工作区干净时才会发生；脏工作区会先 `stash -u` 并打印出来。

## 它**不会**做的事

- 不会删任何文件，不会改 `hub/mailbox` 上的任何东西。
- 不会注册新工作台（`arena-desk/workbench.py`）的开机自启——按你的要求，它按需启动。
- 不会唤醒「关机且 WOL 关闭」的机器——那种情况脚本会明说，而不是让你白等 4 分钟。
- 不会动第二个 worker：**它还会提醒你 `CGMD-Hub-Poll` 与 `CGMD-Hub-Poll-F` 同时在跑**。

## 验收（三证据，全超 75 分钟才算睡了）

```bash
python3 tools/desk.py doctor     # heartbeat / worker_report / desk_commit 三个 age
```

- `alive: true` → 通了。
- `alive: false` 但 `worker_report` 新鲜 → 说明 worker 活着、只是心跳没写，照常派单即可。
- 三个都老 → 照常排队（单子在邮箱里等，醒了就跑，不丢），再看 `docs/DESK-WAKE-zh.md` 的处置顺序。
