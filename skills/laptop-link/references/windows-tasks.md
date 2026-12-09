# Windows 两任务 + 笔记本电源（worker 模式用）

## 两任务

| 任务 | 周期 | 干什么 |
|---|---|---|
| `CGMD-Hub-Poll` | 60 秒 | 拉 pinned 分支 → 自愈 → 跑 mailbox 工单 → 发心跳 |
| `CGMD-Hub-Watchdog` | 5 分钟 | 修缺失的任务/配置，每小时把 AC 休眠超时设为从不 |

注册（一键，幂等，管理员 PowerShell）：

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File skills\laptop-link\scripts\Register-LaptopTasks.ps1
```

它只是调 worker 自带的 `Register-CgmdHubTask.ps1` + `Register-CgmdWatchdogTask.ps1`，
外加笔记本电源设置——逻辑永远以 worker 那两份为准。

两个选项必须有（注册脚本已带，手动排查时核对）：

- `WakeToRun = true`：睡眠可被定时器唤醒跑一轮（从未验证过，别全信）
- `AtLogOn` 触发：重启登录后接着跑

查任务：

```powershell
Get-ScheduledTask -TaskName CGMD-Hub-* | Format-Table TaskName, State
```

看上次跑没跑：任务计划程序 → 历史记录，或克隆目录 `skills/cgmd-hub/state/` 下的
`*-last.*` / `*-call.log`。

## 笔记本电源（一次性，用户亲手设）

任务是 Interactive 类型：停在登录界面不跑——所以要自动登录 + 合盖不睡：

1. 自动登录（netplwiz 去掉"要使用本计算机必须输入密码"，或注册表 AutoAdminLogon）
2. 合盖：控制面板 → 电源 → 关闭盖子 → 接通电源：不采取任何操作（用电池：睡眠，随你）
3. 睡眠/休眠超时（接通电源）：从不（watchdog 每小时会重设 AC 项，合盖项它管不了）
4. precedent：DESKTOP-IEUDGS5 就是自动登录 + 不关机才稳住的

网络：只要能上 github.com 就行，Wi-Fi / 有线 / VPN 都不挑；
`:18765` 面板是本机看的，远端连不上正常。
