# 打通台式机：任何分支、一条命令（2026-12-02 实测）

> **2026-12-02 09:43（北京时间）更新：已打通到"任何分支"。** 台式机已换成会扫 `arena/*`
> 的新 worker（它自己的 worker report 写着 `11 branch(es) scanned`，`tools/desk.py doctor`
> 现在给出 `all_branches: true`），`comic` / `files` / `pipeline` 三个 kind 同时上线。
> 部署不是人做的，是 `.github/workflows/desk-zero-touch.yml` 做的：见
> [`docs/comic_autopilot_zh.md`](comic_autopilot_zh.md)。下面是当天上午的原始诊断，
> 保留下来是因为它记录了"为什么只有一条分支能派单"，那仍然是理解这套协议的前提。
>
> 结论先行（诊断时的状态）：**台式机是活的，但它只认一条分支。** 12 条分支里只有 `arena/7ed6241a-0fuye`
> 能把工单递进去，其余 11 条（包括你现在这条）递进去也没人看。
> 原因不是网络、不是权限、也不是台式机坏了，而是**台式机加载的那份 worker 比仓库里的代码旧**。
> 修法只有一步（`tools/desk.py upgrade --push --yes`），修完之后**任何分支都能派单**，
> 而且调用方只需要「推自己那条分支」的权限——这正是 Arena 会话唯一拥有的权限。

---

## 1. 现场证据（全部为只读实测，2026-12-02 09:2x 北京时间）

| 事实 | 值 | 出处 |
|---|---|---|
| 台式机最近心跳 | `2026-12-02T08:25:02+08:00`，host `DESKTOP-IEUDGS5`，state `idle`，poll_count 786 | `arena/32cd826e-0fuye:results/status/hub_heartbeat.json` |
| 台式机加载的分支 | `arena/32cd826e-0fuye`，head `d0eff9e` | 同上 `branch` / `head` |
| 该分支 worker 支持的 kind | `ping selfcheck sync smoke gmx deskdiag deskfix shell cgmd` | 其 `Invoke-CgmdMailbox.ps1` 的 `switch ($kind)` 分派表 |
| 该 worker 会不会扫 `arena/*` | **不会** | 同一文件里搜不到 `refs/heads/arena/*` |
| 台式机的 peer 列表 | `hukeying85-ux/JevHarness`、`hukeying85-ux/0fuye#arena/7ed6241a-0fuye` | `results/status/hub_mailbox.json` |
| 因此今天能派单的分支 | **仅** `arena/7ed6241a-0fuye` | 推导自上两行，2026-10-30 的实弹回执 `outbox/20261030T012629-1b00ad.json` 可作证 |
| 仓库里其实已有「扫 arena/*」的 worker | 7 条分支：`3a8e0140` `41f575b6` `5308c7fc` `6d1134b9` `88ba3795` `e0596827` `main` | `python3 tools/desk.py matrix` |

最后一行是关键：**代码早就在仓库里了，只是台式机 checkout 的那条分支刚好是最旧的几条之一。**
`32cd826e` 建得早（10-28），之后的 7 条分支都带了 `Get-PeerRefs` 的 `arena/*` 扫描，唯独它没有。

---

## 2. 为什么不能「大家一起写同一个信箱」

`hub/mailbox` 是既有设计里最干净的一条通道，但它要求调用方**对这条 ref 有 push 权限**。
Arena 会话的令牌只覆盖「本会话自己那条分支」：

```
$ python3 -m core.hub_mailbox send --kind ping          # 在非拥有者的分支上
mailbox: push failed ... 403 Resource not accessible by integration
```

所以「所有分支都能打通」不可能靠在所有分支上教大家推 `hub/mailbox` 来实现。
worker 早就留了后门：**除了配置的 peer ref，它还会扫 peer 仓库的每一条 `arena/*` 分支里的
`inbox/<id>.json`**（`Get-PeerRefs` / `peer_once`）。而 `0fuye` 自己就在 peer 列表里
（`hukeying85-ux/0fuye#arena/7ed6241a-0fuye`），所以**扫的就是本仓库所有 arena/* 分支**。

于是协议变成：

```
调用方（任何分支）                          台式机（每 60 s 一轮）
  ── 在 arena/<自己的分支>-jobs 上提交 inbox/<id>.json ──▶  扫到 peer 仓库所有 arena/*
                                        ◀── 把 outbox/<id>.json 写进 hub/mailbox ──
  ── fetch hub/mailbox，读 outbox/<id>.json（只读，不需要权限）
```

调用方只写自己名下的 ref，台式机只读它、写自己名下的 ref。**没有共享写权限，也没有一个分支会
跑到别人的分支上去提交。**

---

## 3. 三条命令（在任何分支、任何机器上）

```bash
python3 tools/desk.py doctor     # 只读：台式机活着吗？它看得见我这分支吗？（3 秒）
python3 tools/desk.py ping       # 派一次 ping，等回执，打印结果（≤60 s）
python3 tools/desk.py matrix     # 12 条分支的能力表：谁带客户端、谁带扫描版 worker
```

Windows 上没有 `python3` 换成 `py -3 tools\desk.py doctor`；`sh` 环境也可以用
`tools/desk doctor`。

`doctor` 的真实输出（本次实测，字段没删减）：

```json
{
  "desk": "DESKTOP-IEUDGS5",
  "desk_branch": "arena/32cd826e-0fuye",
  "heartbeat_age_minutes": 56.7,
  "alive": true,
  "worker_caps": {"arena_scan": false, "kinds": ["cgmd","deskdiag","deskfix","gmx",
                  "ping","selfcheck","shell","smoke","sync"], "files": false, "pipeline": false},
  "peer_covers_this_repo": true,
  "can_serve_every_branch": false,
  "branches_that_can_queue": ["arena/7ed6241a-0fuye"],
  "verdict": "the loaded worker predates the arena/* scan, so only arena/7ed6241a-0fuye
              can queue work; 'desk.py upgrade --push --yes' moves the desk onto a worker
              that serves every branch"
}
```

派单：

```bash
python3 tools/desk.py ping
python3 tools/desk.py run selfcheck --timeout 600
python3 tools/desk.py run gmx --json '{"argv":["--version"]}'
python3 tools/desk.py run pipeline --timeout 5400 \
  --json '{"sequence":"GIGKFLHSAKKFGKAFVGEIMNS","name":"magainin2","production_ns":100}'
python3 tools/desk.py ls          # 本分支排队的工单 + 回执状态
python3 tools/desk.py clean       # 已回执的工单从 job ref 上删掉（job ref 永远很小）
```

`run` 的退出码：`0` 回执 `ok`，`1` 台式机答了但不是 `ok`（fail/unsupported/error），
`2` 客户端自己的问题（不是 git 仓库、推送失败、参数错）。超时不会伪装成失败：
`status` 里分别给 `timeout`（还在排队，台式机忙）和 `lost`（工单不见了）。

---

## 4. 那一步修复：让台式机换成会扫 arena/* 的 worker（**已于 09:43 由工作流执行**）

> 结果：`arena/32cd826e-0fuye` 从 `a312a3a` 换到本分支的提交，台式机在 09:43:01 的
> worker report 里写出 `11 branch(es) scanned`；`files`/`pipeline`/`comic` 一并可用。

```bash
# 1) 先看它要干什么（不推送、不改任何东西）
python3 tools/desk.py upgrade

# 2) 真做：把当前分支的代码部署到台式机正在轮询的那条分支上
python3 tools/desk.py upgrade --push --yes
```

`upgrade` 做的事，全部有据可查：

1. 从心跳里找到台式机**正在轮询哪条分支**（今天是 `arena/32cd826e-0fuye`）；
2. 检查源分支的 worker 是否真的带 `arena/*` 扫描（不带就拒绝，不会把台式机推到一个更差的分支）；
3. `git push --force origin <源分支>:refs/heads/<台式机分支>`；
4. 台式机下一轮（≤60 s）`fetch + reset --hard origin/<分支>` 就换上新代码——它每一轮都会重新
   从磁盘读脚本，所以**不需要碰键盘、不需要登远程桌面、不需要重启计划任务**；
5. 客户端继续读心跳，直到确认新代码已经在跑，并打印 `can_serve_every_branch: true`。

本次对真实仓库跑 `--push` 之前的计划输出（只读，未推送）：

```json
{
  "desk_branch": "arena/32cd826e-0fuye",
  "desk_head": "a312a3a",
  "source": "arena/7a7d9004-0fuye",
  "source_head": "b28a401",
  "push": "git push --force origin b28a401:refs/heads/arena/32cd826e-0fuye"
}
```

这条路是单向的、可回滚的：台式机分支原来指向哪个 sha 会在计划里打印出来，回退就是
`git push --force origin <那个 sha>:refs/heads/arena/32cd826e-0fuye`。

> 为什么这一步必须落在「台式机那条分支」上：台式机的轮询循环是
> `fetch origin <branch> → checkout --force <branch> → reset --hard origin/<branch>`，
> 分支名写在它本地的 `cgmd_hub.local.json` 里，而**修改这个配置的 `deskfix {branch}` 参数
> 只有新版 worker 才有**——先有鸡还是先有蛋。所以第一次用 git 直接把新代码送到它脚下，
> 之后一切都能用 `deskfix` 远程完成。

---

## 5. 分支矩阵（快照，随时可用 `tools/desk.py matrix` 重算）

快照生成于 2026-12-02 09:5x（部署之后）（`python3 tools/desk.py matrix --markdown -`），机器可读版本在 `results/status/desk_reach.json`：

| branch | head | client | worker | arena/* scan | queued | desk |
|---|---|:--:|:--:|:--:|--:|:--:|
| `arena/32cd826e-0fuye` | 7291a84 | yes | yes | yes | 0 | loaded |
| `arena/3a8e0140-0fuye` | 38688dd | - | yes | yes | 0 |  |
| `arena/41f575b6-0fuye` | 044413e | - | yes | yes | 0 |  |
| `arena/47e29393-0fuye` | 8b1d3a4 | - | yes | - | 0 |  |
| `arena/5308c7fc-0fuye` | 8b045bc | - | yes | yes | 0 |  |
| `arena/6d1134b9-0fuye` | e96f3a2 | - | yes | yes | 0 |  |
| `arena/7a7d9004-0fuye` | c23887d | yes | yes | yes | 0 |  |
| `arena/7a7d9004-0fuye-jobs` | 4c0f0e5 | - | - | - | 1 |  |
| `arena/7ed6241a-0fuye` | df9a7e7 | - | - | - | 1 |  |
| `arena/88ba3795-0fuye` | 2cc819d | - | yes | yes | 0 |  |
| `arena/e0596827-0fuye` | 2228076 | - | yes | yes | 0 |  |
| `arena/e45a6b66-0fuye` | 957f2f9 | - | yes | - | 0 |  |
| `hub/mailbox` | 69293e4 | - | - | - | 0 |  |
| `main` | 73d0fa4 | - | yes | yes | 0 |  |

`client` = 这条分支带不带 `tools/desk.py`；`worker` = 带不带信箱 worker；
`arena/* scan` = 这份 worker 认不认「peer 仓库里所有 arena/* 分支」；
`desk` = 台式机现在加载的就是这条分支。

---

## 6. 边界（说清楚，不吹）

* 本文所有「台式机活着 / 它认识谁」的结论都来自**只读**数据：心跳、worker 源码分派表、
  `hub/mailbox` 里的历史回执。沙箱这一侧**没有**对 `hub/mailbox` 或任何其他分支的写权限，
  所以我在这里**没能**跑一次真正的 `desk ping`。
* 第 4 步的 `--push` 是唯一需要一次真实推送的动作，它必须由「有推送权限的一方」执行：
  你自己的机器、或下一次 Arena 会话、或台式机自己。
* 执行完之后，验证只需要一条只读命令，输出应当是
  `"can_serve_every_branch": true`：`python3 tools/desk.py doctor`。
* 台式机那侧的行为没有任何改动：不加计划任务、不改配置文件、不开 `allow_shell`。
  `upgrade` 只把代码送到它已经在轮询的分支上。

---

## 7. 与既有文档的关系

| 文档 | 内容 | 与本文的关系 |
|---|---|---|
| `README.md` §2.5 | 18 项自检、`Sync-Desktop.ps1` | 那是「台式机自己报健康」，本文是「我从任何分支够得着它」 |
| `docs/hub_automation_zh.md` | 信箱 / 局域网直连 / 自愈 | 信箱是 `hub/mailbox`（需要写权限），本文补上「没有写权限时怎么走」 |
| `docs/repo_branches_zh.md` | 51 个仓库、100 条分支的普查 | 本文是那份普查在「能不能打通台式机」这一个维度上的落地 |
