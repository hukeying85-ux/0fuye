# 一键唤醒台式机

> 面向「台式机睡了 / 关过机 / 断过网」，让 Arena 新对话不用等它自己醒。
> 脚本：`arena-desk/scripts/wake_desktop.ps1`（纯 ASCII，Windows PowerShell 5.1 可用）

## 1. 先认清事实（2026-12-08 实测，不是猜）

| 事实 | 证据 |
|---|---|
| 台式机的轮询任务**不需要有人登录** | `CGMD-Hub-Poll` 触发器 = `MSFT_TaskTimeTrigger` + `MSFT_TaskLogonTrigger`（files survey 回执 `a3aa`） |
| 它现在每 60 秒真的在跑 | `last_run 16:29:29`、`next_run 16:30:30`、`last_result 0` |
| **有两个轮询任务同时在跑** | `CGMD-Hub-Poll`（C: 的 wscript）与 `CGMD-Hub-Poll-F`（F: 的 CGMDHub.exe）**同一秒触发** |
| 磁盘不缺空间 | C: 236.7 GB 空闲 / 475.7 GB；F: 1260.6 GB / 3726.0 GB；WSL home 855.5 GB |

所以 12-07 那条「任务只在登录后跑」的猜测是**错的**，已从 skill 里删掉。
真正会「睡着」的情况只有 S3/S4，那才是需要 WOL 的场景。

## 2. 命令

```powershell
# 只看
powershell -File arena-desk\scripts\wake_desktop.ps1 -Action status

# 只看会打哪个包
powershell -File arena-desk\scripts\wake_desktop.ps1 -Action test -Mac 04-D9-8F-2C-11-AE

# 唤醒：魔术包 -> 等心跳 -> 醒了自动派一单 ping
powershell -File arena-desk\scripts\wake_desktop.ps1 -Action wake -Mac 04-D9-8F-2C-11-AE

# 已经醒着但不听话：deskfix + ping
powershell -File arena-desk\scripts\wake_desktop.ps1 -Action heal

# 关旧工作台自启
powershell -File arena-desk\scripts\wake_desktop.ps1 -DisableOldDesk -Action status
```

MAC 只用给一次，会记进 `arena-desk/data/desk-wake.json`。
在台式机上 `getmac /v` 能查；或者给 `-Ip 192.168.110.226` 从 ARP 表里找。

## 3. WOL 到底能不能用（诚实版）

| 条件 | 结果 |
|---|---|
| 网卡驱动里勾了 Wake on Magic Packet + BIOS 允许 | 能唤醒 S3/S4 |
| 关机 S5 且网卡「关机仍供电」 | 部分主板能，部分不能 |
| 路由器/交换机丢了 ARP 条目 | 魔术包出不去，脚本会报「no heartbeat after the magic packet」 |
| 走 Tailscale | 只能等它**恢复后**验证（`-TailscaleIp 100.84.137.117`），Tailscale 本身不能把机器叫醒 |

脚本的做法是：**发完包不算成功，等到 heartbeat 变新鲜才算**。
等不到就直说「WOL 没开或路由器丢了 ARP」，并告诉你排队的单子是安全的（下次开机跑）。

## 4. 顺手要处理的：两个轮询任务

`CGMD-Hub-Poll` 和 `CGMD-Hub-Poll-F` 同一秒触发，属于协议里禁止的「多 worker」：
会抢单、互盖心跳、同一单被答两次。建议保留 F: 那份（`CGMDHub.exe` 静默、路径干净），
停掉 C: 那份的**触发**（不是删任务，随时可恢复）：

```powershell
Disable-ScheduledTask -TaskName 'CGMD-Hub-Poll'
# 确认下一轮只有 F: 在跑
Get-ScheduledTask -TaskName 'CGMD-Hub-Poll*' | Format-Table TaskName, State
```

## 5. 旧工作台的开机自启（只关，不删）

`-DisableOldDesk` 清三处并逐条打印：

| 位置 | 动作 |
|---|---|
| `HKCU:\...\Run` / `HKLM:\...\Run` | 删掉值名含 `ArenaDesk` / `arena-desk` / `Arena Desk` 的项 |
| 两个 Startup 文件夹 | 移到 `%TEMP%\arena-old-desk-<名字>`（不删，可还原） |
| 计划任务 `ArenaDesk*` | `Disable-ScheduledTask` |

新工作台 `arena-desk/workbench.py` **不注册任何自启**，需要时手动开。

## 6. 验收

```bash
python3 tools/desk.py doctor     # 三个 age：heartbeat / worker_report / desk_commit
```

三个全超 75 分钟才算睡；分支头新鲜**不算**证据（谁 push 都会动它）。
