# 全仓·全分支普查：这条「打通台式机」的链到底是怎么搭起来的

> 普查时间：2026-12-03 19:38 +0800（11:38 UTC）。下文每个数字都是 `git` / GitHub API 的实测输出，
> 不是回忆。命令写在每节末尾，方便复核。

---

## 1. 仓库层：40 多个仓库里，只有 2 个在这条链上

| 仓库 | 关系 | 最后一次 push | 是否在链上 |
|---|---|---|---|
| `hukeying85-ux/0fuye` | **基座**（非 fork） | 2026-12-03 09:38 UTC | ✅ 主通道：代码 + 工单 + 回执 |
| `hukeying85-ux/JevHarness` | fork | 2026-11-02 | ✅ 第二 peer：台式机也扫它的 `arena/*` |
| 其余 40+（`leanrea`、`EAgentX`、`awesome-*` …） | 全部 fork / 无关项目 | — | ❌ 与台式机无关 |

```bash
gh api user/repos --paginate -q '.[] | "\(.pushed_at)\t\(.full_name)\t\(.fork)"' | sort -r | head
```

---

## 2. `0fuye` 的全部 16 条 ref（`tools/desk.py matrix` 实测）

| 分支 | tip | 客户端 | worker | 扫 `arena/*` | 角色 |
|---|---|---|---|---|---|
| `arena/32cd826e-0fuye` | `d02cbd0` | ✅ | ✅ | ✅ | **台式机轮询的那条**（部署目标） |
| `arena/7a7d9004-0fuye` | `d02cbd0` | ✅ | ✅ | ✅ | **本会话分支**（= 当前部署内容） |
| `arena/4dd6f102-0fuye` | `fca272c` | ✅ | ✅ | ✅ | 新开的另一个会话 |
| `arena/3a8e0140-0fuye` | `38688dd` | — | ✅ | ✅ | 历史会话（只当 worker 源） |
| `arena/41f575b6-0fuye` | `044413e` | — | ✅ | ✅ | 同上 |
| `arena/5308c7fc-0fuye` | `8b045bc` | — | ✅ | ✅ | 本分支的基线提交 |
| `arena/6d1134b9-0fuye` | `e96f3a2` | — | ✅ | ✅ | 同上 |
| `arena/88ba3795-0fuye` | `2cc819d` | — | ✅ | ✅ | 同上 |
| `arena/e0596827-0fuye` | `2228076` | — | ✅ | ✅ | 同上 |
| `arena/47e29393-0fuye` | `8b1d3a4` | — | ✅ | ❌ | 老 worker（不扫分支） |
| `arena/e45a6b66-0fuye` | `957f2f9` | — | ✅ | ❌ | 老 worker |
| `arena/7ed6241a-0fuye` | `df9a7e7` | — | ❌ | ❌ | 台式机原始 peer（10-30 时代的入口） |
| `arena/7a7d9004-0fuye-jobs` | `0bed7c0` | — | — | — | **本会话的工单信箱**（`inbox/*.json`） |
| `arena/4dd6f102-0fuye-jobs` | `39c97d3` | — | — | — | 另一个会话的工单信箱 |
| `hub/mailbox` | `48f5ab5` | — | — | — | **回执信箱**（297 个 `outbox/*.json`） |
| `main` | `544e475` | — | ✅ | ✅ | 默认分支；`schedule` 定时器只认这里 |

`JevHarness` 的 7 条：`main`、`hub/mailbox`，加 5 条 `arena/*-jevharness`（台式机扫到 6 条 ref）。

```bash
python3 tools/desk.py matrix            # 人读版
python3 tools/desk.py matrix --json     # 机器读版（本表来源）
```

---

## 3. 「打通」其实是三段，缺一段都跑不起来

```
① 部署（代码怎么上机器）
   会话 push 自己的分支
        └─▶ GitHub Actions .github/workflows/desk-zero-touch.yml（仓库自己的令牌 contents:write）
              1) 三个离线测试           ← 不过就不部署
              2) 校验 worker 必须带 arena_scan + comic kind
              3) git push --force HEAD:refs/heads/arena/32cd826e-0fuye   ← 台式机轮询的那条
              4) 读台式机心跳，等 arena_scan=true
              5) 派单：python3 tools/desk.py run comic …
                    │
                    ▼
        台式机（每 60 s）：fetch → checkout --force → reset --hard → 重读磁盘上的 .ps1

② 派单（工单怎么递进去）
   调用方只写「自己名下」的 ref：arena/<我的分支>-jobs:inbox/<id>.json
        └─▶ 台式机扫 peer 仓库的全部 arena/*（0fuye 12 条 + JevHarness 6 条）
            所以任何分支都能派单，而谁都不需要别人的写权限（Arena 令牌只覆盖自己分支）

③ 回执（结果怎么回来）
   台式机执行完 → 把 outbox/<id>.json 推到 hub/mailbox
                → 顺手更新 results/status/hub_mailbox.json（日志尾）和 hub_heartbeat.json
   调用方 fetch hub/mailbox 只读即可，不需要写权限
```

**当年真正“打通”的那一步**是 `python3 tools/desk.py upgrade --push --yes`：把带 `arena/*` 扫描的
worker 推到台式机正在 load 的那条分支。在那之前台式机只认一条分支（`arena/7ed6241a-0fuye`），
之后 `doctor` 才给出 `all_branches: true`。证据见 `docs/desk_all_branches_zh.md`、
`docs/comic_autopilot_zh.md`。

---

## 4. 这条链现在断在哪一段（时间线，全部有 git 证据）

| 北京时间 | 事件 | 证据 |
|---|---|---|
| 15:11 | `comfy` 场景作业 **成功**，产出 3 张 3840×2160 | `hub/mailbox:outbox/20261203T071129-9a15.json` → `ok` |
| 15:17 | `deskfix` **失败**：`panel DOWN \| boot task trigger 1 \| launched False` | `hub/mailbox:outbox/20261203T071729-2e2d.json` → `fail` |
| 15:20 | 台式机最后一次写 git | `hub/mailbox` tip `48f5ab5` |
| 15:20 → 现在 | **静默 4 小时 18 分**，再无任何回执 | `tools/desk.py doctor` 心跳 age = 315.8 min |

日志里还有一条一直存在的隐患（不是这次才出现）：
```
[WARN] peer hukeying85-ux/0fuye … unreachable: git.exe : fatal: unable to access
'https://github.com/…': schannel: next InitializeSecurityContext failed:
SEC_E_ILLEGAL_MESSAGE (0x80090326)
```
13:27、13:46、14:02 三次出现过，之后自行恢复。**那台 Windows 的 git TLS 会偶发失败**；
这次可能就是失败后再没恢复，或机器进入睡眠。

---

## 5. 我这一轮补进仓库的东西（都已 push）

- 把 `.github/workflows/desk-zero-touch.yml` 放进 **`main`**：GitHub 只从默认分支读 `schedule`，
  以前文件只在我这条分支上，所以 `:13/:43` 的定时器**从来没响过**（历史 run 全是 `push` 事件）。
- 回执步骤加 `timeout-minutes: 12` + `continue-on-error`：死掉的台式机再也占不住
  `desk-zero-touch` 并发锁（此前一条 run 卡 1 小时，把之后所有 run 全取消）。
  实测：run `47075410157` 正常 `success` 收尾（旧的那条 `47065087969` 已 cancelled）。
- 每轮发现台式机不应答，就自动补排一条 `deskfix`，机器下次醒来就有活干。
- 部署段现在确实通：`arena/32cd826e-0fuye` = `d02cbd0` = 我的提交。

---

## 6. 现在队列里压着什么（台式机一醒就会按序跑，`max_jobs = 1`）

- `arena/7a7d9004-0fuye-jobs`：6 条 —— `deskfix` ×4、`comic` ×2、`ping` ×1
- `arena/4dd6f102-0fuye-jobs`：1 条（另一个会话也在等，说明不是我一个人的问题）

---

## 7. 为什么“唤醒”这件事我做不了（都实测过）

| 尝试 | 结果 |
|---|---|
| 直连台式机桥接端口 `:8765`，四个地址 `100.84.137.117` / `192.168.110.226` / `172.20.32.1` / `172.17.240.1` | 全部 `TimeoutError` |
| 用 GitHub Actions 代跑 | 仓库没有 self-hosted runner，云 runner 到她家 LAN 无路由 |
| Wake-on-LAN | 同上，没有二层可达性 |

结论：**git 通道是通的（活递得进去、回执读得到），断的是机器那头**。
机器一恢复（开机 / 唤醒 / 重启计划任务 `CGMD-Hub-Poll`），上面 6 条工单会自动执行，
回执自己会回到 `hub/mailbox`，不需要任何人工点击。
