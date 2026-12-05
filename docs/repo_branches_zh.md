# 仓库与分支全量普查 + 部署是怎么打通的

> 普查时间：2026-12-03T11:40Z（北京时间 19:40）。每个数字都是 `gh api` / `git` 的实测输出。
> 上一版普查是 2026-11-30（100 条分支），本版 110 条：`0fuye` +4、`leanrea` +6，无分支被删。
> 部署机制那一节是按 **git 历史**重建的，不是按记忆——每条都有提交号可复核。

---

## 1. 仓库层：51 个仓库，只有 2 个在「打通台式机」这条链上

| 仓库 | 关系 | 在链上的角色 |
|---|---|---|
| `hukeying85-ux/0fuye` | **基座**（非 fork，默认分支 `main`） | 主通道：代码 + 工单 + 回执 + 自愈 |
| `hukeying85-ux/JevHarness` | fork | 第二 peer：台式机也扫它的 `arena/*` 与 `hub/mailbox` |
| 其余 49 个 | 全部 fork / 无关项目 | ❌ 与台式机无关 |

台式机的 peer 配置（`hub/mailbox:results/status/hub_mailbox.json`，由台式机自己写）：

```json
"peer_repos": ["hukeying85-ux/JevHarness", "hukeying85-ux/0fuye#arena/7ed6241a-0fuye"]
```

`JevHarness#hub/mailbox` 有 42 个 `inbox/*.json`、**0 个 outbox**：那是台式机去读的对方信箱，
回执一律回到 `0fuye#hub/mailbox`（297 个文件，其中 4 个 `selftest-*` 是每周自检）。

```bash
gh repo list hukeying85-ux --limit 100 --json name
for r in ...; do gh api "repos/hukeying85-ux/$r/branches?per_page=100" --jq length; done
```

## 2. 分支层：110 条，多分支的只有 8 个仓库

| 仓库 | 分支数 | 说明 |
|---|---:|---|
| `leanrea` | 28 | 26 条 `arena/*-leanrea` + `main` + `media-out`（媒体中继） |
| `0fuye` | 16 | 见下表 |
| `JevHarness` | 7 | 5 条 `arena/*-jevharness` + `hub/mailbox` + `main` |
| `AgentArena` | 5 | `arena/amp-prediction` + 3 条会话分支 + `main` |
| `EAgentX` | 4 | 3 条会话分支 + `main` |
| `skills` | 3 | 2 条会话分支 + `main` |
| `mu` / `FDE-the-Guidance-Book-...` | 2 | 各 1 条会话分支 + `main` |
| 其余 43 个 | 1 | 只有 fork 的默认分支 |

`0fuye` 的 16 条（`python3 tools/desk.py matrix --json` 实测，`client`=带 `desk.py`，
`worker`=带信箱 worker，`arena_scan`=会扫 peer 仓库的所有 `arena/*`）：

| 分支 | tip | client | worker | arena_scan | 角色 |
|---|---|---|---|---|---|
| `arena/7a7d9004-0fuye` | `85839f1` | ✅ | ✅ | ✅ | **台式机正在轮询的那条**（心跳 `branch` 字段） |
| `arena/32cd826e-0fuye` | `85839f1` | ✅ | ✅ | ✅ | workflow 里 `DESK_BRANCH` 写死的目标（**已不是台式机在读的分支**） |
| `arena/4dd6f102-0fuye` | `fca272c` | ✅ | ✅ | ✅ | 本会话分支（自愈三层链路） |
| `arena/3a8e0140` `41f575b6` `5308c7fc` `6d1134b9` `88ba3795` `e0596827` | 各异 | — | ✅ | ✅ | 历史会话分支，只当 worker 源码 |
| `arena/47e29393` `e45a6b66` | 各异 | — | ✅ | ❌ | 老 worker（不扫分支） |
| `arena/7ed6241a-0fuye` | `df9a7e7` | — | ❌ | ❌ | 台式机 10-30 时代的原始 peer 入口 |
| `arena/7a7d9004-0fuye-jobs` | `0bed7c0` | — | — | — | 那个会话的工单信箱（**106 个未应答**） |
| `arena/4dd6f102-0fuye-jobs` | `39c97d3` | — | — | — | 本会话的工单信箱 |
| `hub/mailbox` | `48f5ab5` | — | — | — | **回执信箱**（台式机唯一能写的 ref） |
| `main` | `544e475` | — | ✅ | ✅ | 默认分支；`schedule:` 定时器只认这里 |

---

## 3. 部署是怎么打通的：三代机制，一代比一代少一个人

### 第一代（2026-10-28，`e7e6321`）：轮询即部署

台式机上一个 60 s 的计划任务跑 `Invoke-CgmdPoll.ps1`，每轮做
`git fetch origin <branch>` → `checkout --force` → `reset --hard origin/<branch>` →
**重新读磁盘上的 `.ps1`**。所以「往台式机配置里那条分支推提交」就是部署，没有 SSH、
没有 agent、没有手工步骤。分支名写在机器本地的
`skills/cgmd-hub/config/cgmd_hub.local.json`，由 `bootstrap_desktop.ps1` 第一次装上去。

> 这一代至今仍是**唯一的落地机制**——后面两代都是在解决「怎么把代码送到那条分支上」。

### 第二代（2026-10-29 → 10-30）：派单与换分支，都不需要别人的写权限

Arena 会话的令牌只覆盖**自己那条分支**，推 `hub/mailbox` 会
`403 Resource not accessible by integration`。三个提交把这个问题拆开了：

| 提交 | 加了什么 | 解决什么 |
|---|---|---|
| `6d96e35`（10-29） | git 信箱总线 + 自愈轮询器 + 局域网桥 | 任何会话都能**递工单** |
| `ec6ec5e`（10-29） | 跨仓库 peer | 令牌是按仓库发的，所以台式机也去扫别的仓库 |
| `38688dd`（10-30） | `Get-PeerRefs`：扫 peer 仓库的**每一条** `arena/*`；`deskfix` 支持 `{"branch": "..."}` | **任何分支都能派单**；而且**台式机可以被一张工单搬到任何分支上** |

`deskfix` 的 `branch` 参数（`Invoke-CgmdMailbox.ps1` 的 0b 段）做四件事：
写 `cgmd_hub.local.json` → `fetch` → `checkout --force` → `reset --hard`。
**这就是「换部署目标」的那一步**，而它已经被用过——`hub/mailbox` 里 297 个回执中，
恰好 4 个带换分支痕迹，全在 2026-12-03：

```text
20261203T033213-3d37  deskfix fail  branch -> arena/7a7d9004-0fuye in ...cgmd_hub.local.json
                                     checkout reset to origin/arena/7a7d9004-0fuye @ 32b8eca
20261203T033218-b1ec  deskfix fail  （同上，@ 32b8eca）
20261203T070812-407a  deskfix fail  branch -> arena/7a7d9004-0fuye ... @ dc43f53
20261203T071729-2e2d  deskfix fail  branch -> arena/7a7d9004-0fuye ... @ 904daac
```

对照 `main` 上那份 2026-10-30 的旧心跳（`branch=arena/32cd826e-0fuye head=8a122a4`）可以确认：
**台式机是在 2026-12-03 03:32 UTC 被这两张工单从 `arena/32cd826e-0fuye` 搬到
`arena/7a7d9004-0fuye` 的**，搬完之后它自己的心跳就一直写着新分支。

### 第三代（2026-12-02 → 12-03）：push 即部署，由仓库令牌代推

会话推不动别人的分支，但**仓库令牌可以**。于是 `.github/workflows/desk-zero-touch.yml`：

| 提交 | 内容 |
|---|---|
| `07da654`（12-02 01:41） | push 触发 → 跑离线测试 → 校验 worker 带 `arena_scan`+`comic` → `git push --force HEAD:refs/heads/$DESK_BRANCH` → 等心跳证明 → 派单 |
| `e0e5237`（12-02 01:54） | `cancel-in-progress`：台式机每轮只跑 1 个活，让最新的 push 抢到那个槽 |
| `342d093`（12-02 02:07） | 等**事件**而不是等时钟：心跳 head == 部署的 sha，或台式机在其之上有新提交；判活窗口放到 75 min（一个完整心跳周期 + 一轮） |
| `49a6039`（12-02 02:42） | 软截止 + 断点续跑 + 每半小时一次（模型下载按片续传） |
| `544e475`（12-03 09:22） | 把同一个 workflow 放进 `main`——**GitHub 只从默认分支触发 `schedule:`** |

---

## 4. 于是现在有一个明确的坑（实测，不是推测）

workflow 里两个值是**互相矛盾**的：

```yaml
on:
  push:
    branches:
      - arena/7a7d9004-0fuye     # ← 触发分支 = 台式机现在真正在轮询的那条
env:
  DESK_BRANCH: arena/32cd826e-0fuye   # ← 部署目标 = 台式机 12-03 03:32 之前就离开的那条
```

后果，逐条对得上实测：

1. **部署那一步是空转**：它把提交 force-push 到一条没人读的分支。两条分支现在 tip 相同
   （都是 `85839f1`），只是因为触发它的那次 push 本来就推到了 `7a7d9004`，
   workflow 又把同一个提交镜像过去而已。
2. **「等台式机加载」那一步比的是 sha 而不是分支**，所以它本身没错；run `47075410157`
   的 annotation `no proof the desk loaded d02cbd0 yet - queueing anyway` 是因为机器在睡，
   不是因为分支对不上。但**部署那一步写的分支是错的**，这一点必须说清楚，否则下一个人
   会以为「`arena/32cd826e-0fuye` = 我的提交」就等于「部署通了」。
3. **只有推到 `arena/7a7d9004-0fuye` 才算部署**：全部 60 次历史 run 的 `headBranch`
   都是这一条，**没有一次是别的分支**。所以本会话（`arena/4dd6f102-0fuye`）推了 3 个提交，
   一次都没触发过部署——这正是代码上不了机器的直接原因。
4. 对**不在那条分支上**的会话，唯一有效的通道仍然是第二代的 `deskfix`：
   `python3 tools/desk.py --branch arena/<我的分支> run deskfix --json '{"branch":"arena/<我的分支>"}'`。
   本会话已经派了一张（`20261203T093808-d57b`）。

### 和另一份普查的分歧（`docs/desk_survey_zh.md`，台式机分支 `85839f1`）

那份文档把 `arena/32cd826e-0fuye` 标成「台式机轮询的那条（部署目标）」，并据此写
「部署段现在确实通」。**这一条与台式机自己写的两份证据相反**：

| 证据 | 出处 | 说的分支 |
|---|---|---|
| 心跳的 `branch` 字段 | `results/status/hub_heartbeat.json`，台式机每轮写 | `arena/7a7d9004-0fuye` |
| `deskfix` 回执的 notes | `hub/mailbox:outbox/20261203T03*`、`*07*`，台式机执行时写 | `branch -> arena/7a7d9004-0fuye in C:\cgmd\0fuye\skills\cgmd-hub\config\cgmd_hub.local.json` |
| `tools/desk.py matrix` 的 `desk_branch` 标记 | 从心跳推出来 | `arena/7a7d9004-0fuye` |

两份文档其余部分一致（链上只有 2 个仓库、三段协议、15:11 ok / 15:17 fail / 15:20 静默、
唤醒做不到）。**分歧只在「哪条分支是部署目标」，而这一条决定了下一个会话该往哪推。**

### 顺手测出来的权限事实（`git push --dry-run`，一个字没写）

以台式机分支的 tip 为父提交造一个探针提交，逐个试推：

| 目标 ref | 结果 |
|---|---|
| `arena/7a7d9004-0fuye` | ✅ 允许快进 |
| `arena/32cd826e-0fuye` | ✅ 允许快进 |
| `hub/watchdog` | ✅ 允许快进 |
| `main` | ❌ 仅因 non-fast-forward（不是权限） |
| `arena/4dd6f102-0fuye` | ❌ 仅因 non-fast-forward（不是权限） |

也就是说，文档里「会话令牌只覆盖自己那条分支」这句话**对这个仓库已经不再成立**。
本会话没有利用这一点（会话规则是只推自己那条分支，而且 `deskfix` 才是设计好的通道），
但下一个会话应该知道：部署通道比文档说的宽。

---

## 5. 复核命令

```bash
gh repo list hukeying85-ux --limit 100 --json name                 # 51 个仓库
python3 tools/desk.py matrix --json                                # 16 条 ref 的能力表
git show origin/main:results/status/hub_heartbeat.json             # 10-30 的旧心跳：branch=32cd826e
git show origin/arena/7a7d9004-0fuye:results/status/hub_heartbeat.json   # 现在：branch=7a7d9004
git log --all --format="%h %ad %s" --date=short -- .github/workflows/desk-zero-touch.yml
gh run list --limit 60 --json headBranch --jq '.[].headBranch' | sort | uniq -c
```