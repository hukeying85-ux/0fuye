---
name: laptop-link
description: Link the user's Windows laptop into the 0fuye git-mailbox loop on the pinned branch, as a client (dispatch + verify from the laptop) or as a worker (the laptop executes jobs). Use when the user says 打通/连接/配好笔记本/新机器, or when a machine needs (re)linking. Daily dispatch on an already-linked machine belongs to cgmd-hub instead.
---

# Laptop Link：把笔记本打进 git 信箱环路

一句话：**先判断你在哪，再决定动哪边——云端永远碰不到笔记本，只能递过去一条命令。**

## 0. 先判断（每次先做）

| 你在哪里 | 笔记本系统 | 走哪条路 |
|---|---|---|
| 笔记本本机（Claude Code / 本地终端） | Windows | §1 本机打通 |
| 笔记本本机 | macOS / Linux | §1a：只有 client 模式 |
| 云端沙箱（Arena） | 任意 | §2：递一条命令 + 远程验证 |

固定常量（2026-12-06 普查 51 仓 111 分支后定死，证据见 `references/repo-survey.md`）：

- 仓库 `https://github.com/hukeying85-ux/0fuye.git`，分支 `arena/4dd6f102-0fuye`
- 本机目录 `C:\cgmd\0fuye`（和台式机同路径，所有文档 verbatim 可用）
- 两任务：`CGMD-Hub-Poll`（60 秒）+ `CGMD-Hub-Watchdog`（5 分钟），都要 WakeToRun + AtLogOn

## 1. 本机 Windows：三步打通

**第 1 步——client 模式（5 分钟，零风险，先做这个）：**

```powershell
git clone --branch arena/4dd6f102-0fuye https://github.com/hukeying85-ux/0fuye.git C:\cgmd\0fuye
cd C:\cgmd\0fuye
python tools/desk.py doctor
```

`doctor` 读出 `desk_branch` + `alive` 即打通 client：从此这台笔记本能派单、能验活、能收回执。

**第 2 步——验活 + 探针（证明环路真通）：**

```powershell
python tools/desk.py run ping --timeout 300
python tools/desk.py show <job-id>
```

`status: ok` = 环路通。若 `alive: false` 先照常排队（单子在邮箱里等，醒了就跑，不丢），
再读 `references/runbook.md`。

**第 3 步——worker 模式（可选，让笔记本自己跑活）：**

管理员 PowerShell 跑一次（幂等，只修不坏）：

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File skills\laptop-link\scripts\Register-LaptopTasks.ps1
```

它调 worker 自带的两个 Register 脚本注册两任务，外加笔记本电源设置（合盖无操作、AC 永不休眠）。
等约 2 分钟，`doctor` 的 `host` 变成这台笔记本名 = worker 上线。

**单 worker 铁律**：pinned 分支同一时间只许一台机器轮询（心跳/回执文件都是单写者，
两台同时跑会抢单 + 互盖证据）。台式机醒着就别开笔记本 worker；要交接看 runbook。

GPU 活（video/comfy/gmx/pipeline）要台式机那套栈——无 GPU 笔记本当 worker 时只接 CPU 活，
GPU 单会回 `unsupported`，等交接回台式机再跑。不确定就先 `run ping`。

## 1a. 本机 macOS / Linux：只有 client 模式

clone + `python3 tools/desk.py doctor/run/show` 全可用；worker（PS1 轮询）是 Windows-only，
跨平台 worker 需求见 `references/protocol.md` 末尾。日常用 client 足够。

## 2. 云端：你只能做两件事

1. **递一条命令**：把 `references/bootstrap-prompt.md` 整段发给用户，让他在笔记本本机 agent 里粘贴。
   首次打通必须有这一次本地执行（要管理员权限 + GitHub 凭证），除此之外不许再让用户粘贴任何命令。
2. **远程验证**：`doctor`（看 `alive` + `host`）→ `run ping --timeout 300` → `show`。
   `HTTP 403 Resource not accessible by integration` = 跨仓 token 隔离，不是机器掉线（见 runbook）。

## 3. 三种状态（汇报必须用这些词，复用 cgmd-hub §0）

- **代码已提交**：文件在分支里，有 SHA。
- **已部署**：机器实际克隆的 tree 里有该文件。
- **已加载并实测**：对应 kind 的真实回执成功，且 detail 能证明脚本/工作目录/输出。

## 4. 硬边界

1. 分支 pinned：永远 `arena/4dd6f102-0fuye`，不许 `deskfix branch=` 搬
   （JevHarness 那份 skill 里写的 `32cd` 已过期）。
2. 活没活只看三样（心跳 / worker 报告 / 机器自己的 `[desktop hub]` 提交），全超 75 分钟 = 睡了；
   分支头新鲜不算。
3. 找机器看自愈报告（`desk_selfheal.json` 的 `branch` + `host`），心跳文件会被合并拷贝，别信。
4. 不许手改 `hub_mailbox.json` / 心跳 JSON；不许向用户索要 token（凭证只走 bootstrap 本地输入）。
5. 同局域网才有 `:8765` 亚秒直连（`core.desk_bridge`）；云端沙箱连 192.168/100.64 永远不通，别试。

## 5. 何时读哪个 references/

- `references/protocol.md`：要发非 ping 的活、要看回执字段、要理解分支分工、要跨平台 worker。
- `references/windows-tasks.md`：任务没跑、电源 / 合盖 / 自动登录问题。
- `references/runbook.md`：`alive: false`、交接两台机器、403、回执验真。
- `references/bootstrap-prompt.md`：云端递给用户的整段话。
- `references/repo-survey.md`：被问"凭什么这么定"时，51 仓 111 分支的证据表。
- `scripts/check_link.py`：一键验活（`python scripts/check_link.py --repo C:\cgmd\0fuye`）。
