# 断联 / 重启后，怎么把这边重新叫醒

> 面向「笔记本重启了 / 断了网 / 换了网络 / 关了盖子」之后，
> 让 Arena 的新对话**立刻**又能派单。全程不需要你粘命令——脚本在仓库里。

## 1. 三条命令（Windows）

```powershell
# 只看
powershell -NoProfile -ExecutionPolicy Bypass -File arena-desk\scripts\wake_laptop.ps1 -Status

# 唤醒（拉分支 + 重注册两个计划任务 + 电源设置）
powershell -NoProfile -ExecutionPolicy Bypass -File arena-desk\scripts\wake_laptop.ps1

# 关掉旧 Arena Desk 的开机自启（三处）
powershell -NoProfile -ExecutionPolicy Bypass -File arena-desk\scripts\wake_laptop.ps1 -DisableOldAutostart
```

Linux / WSL / macOS 只能当 client：

```bash
bash arena-desk/scripts/wake_laptop.sh --status
bash arena-desk/scripts/wake_laptop.sh --wake       # 同步 git + doctor，不碰计划任务
```

## 2. 为什么「重启后不轮询」是必然的，不是偶发

2026-12-07 的实测结论：`CGMD-Hub-Poll` 是 **Interactive** 类型计划任务，
**只在有人登录桌面之后**才启动。所以：

- 机器开着、停在登录界面 → 不轮询；
- 显示器花屏、根本登不进去 → 不轮询；
- 笔记本合盖休眠 → 不轮询。

`wake_laptop.ps1` 把触发类型换成 **S4U + AtStartup**，从此开机就轮询，不需要人工登录。
（S4U 注册需要管理员 PowerShell；没权限时脚本会明确说「needs an ADMIN shell」，
并保留原来的 Interactive 任务，不会把它删掉。）

## 3. 断网 / 换网络

`-Status` 第一件事就是 HEAD `https://github.com/`：
连不上就直接 FAIL 并提示 VPN / 代理 / DNS，而不是让你去怀疑台式机。
这一步能省掉最长的那种误判——把「本机没网」当成「台式机睡了」。

## 4. 旧 Arena Desk 的开机自启

`-DisableOldAutostart` 会清三处，并逐条打印它动了什么：

| 位置 | 动作 |
|---|---|
| `HKCU:\...\CurrentVersion\Run` | 删掉值名含 `ArenaDesk` / `arena-desk` / `Arena Desk` 的项 |
| `HKLM:\...\Run`（含 WOW6432Node） | 同上；需要管理员，没权限会提示而不会静默失败 |
| 两个 Startup 文件夹 | 移到 `%TEMP%\arena-old-desk-<名字>`（**不删**，可还原） |
| 计划任务 `ArenaDesk*` | `Disable-ScheduledTask` |

**新工作台 `arena-desk/workbench.py` 故意不注册任何自启**：它是按需启动的本地页面。

## 5. 验收（三证据）

```bash
python3 tools/desk.py doctor
```

看三个数字，不是看分支新不新鲜：

| 字段 | 含义 | 阈值 |
|---|---|---|
| `heartbeat_age_minutes` | 台式机心跳 | > 75 分钟算可疑 |
| `worker_report_age_minutes` | worker 自报（更实时） | > 75 分钟算可疑 |
| `desk_commit_age_minutes` | 台式机自己推的 `[desktop hub]` 提交 | > 75 分钟算可疑 |

三个全超 75 分钟 = 真睡了。此时**照常派单**（单子在邮箱里排队，醒了就跑，不丢），
再按 `deskdiag → deskfix → sync → selfcheck` 的顺序处置。

## 6. 单 worker 铁律

同一条固定分支同一时间**只允许一台机器轮询**：心跳、自愈报告、mailbox 记账都是单写者，
两台同时跑会抢单 + 互盖证据。交接时先禁用旧机器的
`CGMD-Hub-Poll` **和** `CGMD-Hub-Watchdog`（只停 poll 没用，watchdog 会自己补注册）。
