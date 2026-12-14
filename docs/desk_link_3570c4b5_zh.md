# 打通台式机：`arena/3570c4b5-0fuye` 实测记录（2026-12-14）

> 结论先行：**已打通**。从本分支（`arena/3570c4b5-0fuye`）派出的 `ping` 与 `selfcheck`
> 两张工单，台式机 `DESKTOP-IEUDGS5` 均已执行并回执，`doctor` 结论为
> `can_serve_every_branch: true`。本文记录实测证据与复用命令。

## 1. 分支关系（为什么这条分支能派单）

| 角色 | 分支 | 说明 |
| --- | --- | --- |
| 本会话分支 | `arena/3570c4b5-0fuye` | 本次打通的发起方，工单写在 `arena/3570c4b5-0fuye-jobs` |
| 台式机轮询分支 | `arena/4e1c3d5c-0fuye` | 本分支的父分支；台式机心跳 `branch` 字段指认它，`doctor` 的 `desk_branch` 亦然 |
| 回执信箱 | `hub/mailbox` | 台式机唯一能写的 ref，`outbox/<id>.json` 只读可取 |

协议（见 `docs/desk_all_branches_zh.md`）：调用方只写自己名下的
`arena/<分支>-jobs`，台式机每 60 s 扫 peer 仓库的全部 `arena/*` 分支收单，
回执写 `hub/mailbox`。本分支的 worker 已带 `arena/*` 扫描
（`doctor` 的 `worker_caps.arena_scan: true`），所以不需要 `upgrade`。

## 2. 实测证据

### 2.1 `doctor`（只读，3 秒）

```bash
python3 tools/desk.py doctor
```

关键字段：`alive: true`、`desk_branch: arena/4e1c3d5c-0fuye`、
`can_serve_every_branch: true`、`queued_on_desk: 0`、
`verdict: "every branch can queue work; use 'desk.py run <kind>'"`。

### 2.2 `ping`（回执 `ok`）

```bash
python3 tools/desk.py run ping --timeout 600 --note "arena/3570c4b5-0fuye 打通验证 ping"
```

- 工单：`20261214T071828-b63b`，`arena/3570c4b5-0fuye-jobs:inbox/`
- 回执：`hub/mailbox:outbox/20261214T071828-b63b.json`，`status: ok`
- 台式机执行时间：`2026-12-14T15:20:43+08:00`（排队后约 135 s）
- 摘要：`DESKTOP-IEUDGS5 alive, gmx 2025.1, 1 gpu(s)`；
  RTX A4000 16 GB（驱动 596.71）、48 CPU、`ready: true`

### 2.3 `selfcheck`（回执 `warn`，0 项失败）

```bash
python3 tools/desk.py run selfcheck --timeout 600 --note "arena/3570c4b5-0fuye 打通验证 selfcheck"
```

- 工单：`20261214T072400-f616`；台式机执行 34 s（`15:26:15 → 15:26:49`）
- 结论：`15 pass / 3 warn / 0 fail`，`exit_code: 6`（按 README §2.5，
  6 = 有告警但可接任务）。信箱把非 `ok` 记为 `fail`，`run` 因此退出 1，
  **这不代表失败**——`detail.report.overall` 为 `warn` 且 `failed: 0`。
- 3 条 `warn` 全部是 Martini 流水线依赖（`martini_v3.0.0.itp`、
  `vermouth/insane/MDAnalysis/matplotlib`、`martinize2/insane` 不在 PATH），
  原生 GROMACS 路径不受影响。
- 核心项全绿：`repo`、`origin`、`branch`（`arena/4e1c3d5c-0fuye @ 2d7137d20` 同步）、
  `creds`、`wsl`（Ubuntu-18.04）、`gpu`、`gromacs`（2025.1 CUDA）、`disk`（855.6 GB）、
  `launcher`、`desk-src`、`desk-app`（Arena Desk 2.8.0）、`desk-http`（`:18765` up）、
  `gmxrun`（2026-12-13 的 100 ps 实跑）、`task`（`CGMD-Hub-Poll` Ready）、`beacon`。

### 2.4 收尾

```bash
python3 tools/desk.py clean   # removed 2 answered request(s)
python3 tools/desk.py ls      # no queued jobs on arena/3570c4b5-0fuye-jobs
```

## 3. 两个实测教训（复用时注意）

1. **回执是批量推的，`--timeout` 要给足。** 台式机执行很快（`ping` 0.26 s、
   `selfcheck` 34 s），但回执攒批推送：本次 `ping` 15:20:43 执行、15:23:38 才落到
   `hub/mailbox`（与另一会话的工单同批）。第一次用 `--timeout 300` 在
   15:23:36 超时，**只差 2 秒**。复用一律 `--timeout 600`。
2. **文档里的 `desk.py ping` 不存在。** `docs/desk_all_branches_zh.md` 等写的是
   `python3 tools/desk.py ping`，实际子命令是 `run`：
   `python3 tools/desk.py run ping`。`desk.py --help` 可查。

## 4. 复用命令（任何分支）

```bash
python3 tools/desk.py doctor                          # 只读：活着吗？看得见我这分支吗？
python3 tools/desk.py run ping --timeout 600          # 最轻的打通验证
python3 tools/desk.py run selfcheck --timeout 600     # 18 项自检（warn 也算通）
python3 tools/desk.py ls                              # 本分支工单 + 回执状态
python3 tools/desk.py show <job-id>                   # 读一张回执
python3 tools/desk.py clean                           # 已回执工单从 job ref 删掉
python3 -m core.desk_watchdog check                   # 机器外判定 alive/stale/down
```
