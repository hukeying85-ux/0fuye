# 台式机（DESKTOP-IEUDGS5）跨分支全链路排查与打通报告（2026-12-11）

## 1. 实时状态与阻塞根因

对 `0fuye` 全部分支（`arena/3bc5dd44-0fuye`、`arena/9f31a401-0fuye`、`arena/696fc06f-0fuye`、`arena/7de2a812-0fuye`、`arena/71b0ac68-0fuye`、`arena/e4e7e264-0fuye`、`hub/mailbox`、`hub/watchdog`、`main`）以及 8 个关联仓库（`JevHarness`、`0fuye`、`leanrea`、`EAgentX`、`FDE-the-Guidance-Book-of-Forward-Deployed-Engineer`、`skills`、`mu`、`AgentArena`，共 60+ 引用）的排查结论如下：

1. **当前真实运行分支**：`DESKTOP-IEUDGS5` 当前绑定轮询 `arena/9f31a401-0fuye`（`poll_count: 96`）。
2. **今天停摆时间线（北京时间 2026-12-11）**：
   - `02:44:46+08:00`：最后一次正常心跳提交（`71733a05`）。
   - `09:09:07–09:11:02+08:00`：`Invoke-SelfHeal` 唤醒执行并处理 `heal-i2v132-20261210T213301`（`a9b543c7`），将 AC/DC 休眠超时设为 `0`，随后进入 `Invoke-MailboxOnce`（95 分钟超时）。
   - `09:11:31+08:00`（`cff925dd`）与 `11:04:46+08:00`（`0fd260d4`，`heal-20261211T030446`）写入的自愈请求已等待超过 2 小时仍未认领，说明台式机自 09:11 起处于**关机 / 睡眠 / Windows 锁屏界面（计划任务默认 `Interactive` 仅登录态触发）**，或旧版 `Invoke-CgmdMailbox.ps1` 在无超时的全量 `git fetch` 上卡死。
3. **跨分支与跨仓库代码根因（已在 `arena/3bc5dd44-0fuye` 整合修复）**：
   - **`$ref` 变量覆盖 Bug**：`Invoke-CgmdMailbox.ps1` 中 `Get-PeerRepos` 的局部变量 `$ref` 因 PowerShell 不区分大小写而覆盖脚本参数 `$Ref`（`hub/mailbox`），导致 `0fuye#arena/7ed6241a-0fuye` 之后的所有 6 个关联仓库都被强制去查不存在的 `arena/7ed6241a-0fuye`。已改为 `$peerRef = [string]$Ref`。
   - **3.6 GB 大仓库全量拉取卡死**：`9f31a401` 缺少 `696fc06f` 的浅层过滤拉取；扫描 `leanrea`（28 分支、3.6 GB）等仓库时每分支逐个 `ls-remote` + 全量 `fetch`，极易打满 95 分钟轮询锁。已整合单次合并 `--depth 1 --filter=blob:limit=64k` + `http.lowSpeedLimit=1024 -c http.lowSpeedTime=30` + `peer-refs.json`（3 分钟缓存）+ `peer-rotation.json`（120 秒周期预算）。
   - **`peer request JSON could not be parsed` 误报**：`Invoke-Git` 使用 `& git ... 2>&1 | Out-String`，既把 git stderr 混入 stdout，又在中文 Windows PowerShell 5.1 默认 GBK（CP936）下解码 UTF-8 JSON，导致同一请求偶发解析失败（如 `20261209T071621-0869` 失败而完全一致的重试 `20261209T072220-cbef` 成功）。已新增 `Invoke-GitStdoutUtf8`（UTF-8 编码 + stdout/stderr 严格分离），并回退拉取大 blob 后再解析。
   - **重叠轮询误删锁 & 僵尸锁清理慢**：整合 `9f31a401` 的 `Clear-PollPid` 宿主 PID 校验（避免抢锁失败进程误删运行中的 `poll.pid`）与 `Invoke-CgmdWatchdog.ps1` 的 `OrphanMinutes = 2` 快速清锁，以及 `696fc06f` 的 `Invoke-CgmdUnstick.ps1` 一键救活脚本。
   - **工作流与 CLI 对齐**：更新 `.github/workflows/desk-zero-touch.yml` 监听 `arena/*`（排除 `*-jobs` 与 `[desktop hub]` 自提交防环），更新 `tools/desk.py` 补全 `comfy`/`toonflow` 并让 `matrix` 默认打印分支能力表。

## 2. 一键恢复操作（若台式机目前不在运行或处于锁屏界面）

由于没有任何远端分支能在 Windows 关机/睡眠/锁屏（`Interactive` 模式）时物理开机，若台式机尚未上线，在台式机前执行一次即可：

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File C:\cgmd\0fuye\skills\cgmd-hub\runner\Invoke-CgmdUnstick.ps1
```

若需要**锁屏/未登录状态下也自动后台响应**，以管理员 PowerShell 注册 `S4U` 计划任务：

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File C:\cgmd\0fuye\skills\cgmd-hub\runner\Register-CgmdHubTask.ps1 -RunWithoutLogon
```

完成恢复且合并本分支（PR 到 `main` 或由 `desk-zero-touch` / `desk.py upgrade` 部署到台式机分支 `arena/9f31a401-0fuye`）后，所有排队任务与本分支探针 `inbox/20261211T033200-3bc5dd.json` 将自动被认领并把回执写入 `hub/mailbox:outbox/`。
