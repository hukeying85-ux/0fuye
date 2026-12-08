# 全仓库 / 全分支打通清单（2026-12-07 实测）

台式机 `DESKTOP-IEUDGS5`（Tailscale `100.84.137.117`，面板 `:18765`，局域网桥 `:8765`）
只有**一套**基座：`CGMD-Hub-Poll` 定时任务 → `Invoke-CgmdMailbox.ps1`。
所以"打通"不是每个仓库装一台 worker，而是让这一台 worker**看得见**每个仓库的每一个
`arena/*` 分支，并把这些分支上的 `inbox/<id>.json` 跑掉、把回执写到 `0fuye` 的
`hub/mailbox` 分支 `outbox/<id>.json`。

## 一、账号下的仓库全景

`gh repo list hukeying85-ux` → **51 个仓库**。

| 分类 | 数量 | 说明 |
| --- | --- | --- |
| 有 `arena/*` 分支（可以排单） | **8** | 见下表，已全部写进台式机 `peer_repos` |
| 只有 `main` / `master` / `release/*` | **43** | 没有 Arena 会话分支，没有信箱可看，**无需也无法打通** |

## 二、8 个可排单仓库 × 现状

| 仓库 | 分支总数 | `arena/*` | `hub/mailbox` | worker 脚本 | `tools/desk.py` 客户端 | 信箱里待处理 |
| --- | --- | --- | --- | --- | --- | --- |
| `0fuye` | 19 | 16 | 有（台账 654 封回执） | **有**（`main`） | 仅 `arena/4dd6f102`、`arena/7a7d9004`、`arena/32cd826e` | 4 + 8 + 1 + 4 封 |
| `leanrea` | 28 | 26 | 无 | 无 | 无 | 0 |
| `EAgentX` | 4 | 3 | 无 | 无 | 无 | 0 |
| `FDE-the-Guidance-Book-of-Forward-Deployed-Engineer` | 2 | 1 | 无 | 无 | 无 | 0 |
| `JevHarness` | 7 | 5 | 有（只有 `inbox/`，没有 `outbox/`） | 无 | 无 | 0 |
| `skills` | 3 | 2 | 无 | 无 | 无 | 0 |
| `mu` | 2 | 1 | 无 | 无 | 无 | 0 |
| `AgentArena` | 5 | 4 | 无 | 无 | 无 | 0 |

结论：

* **只有 `0fuye` 是真正的"客户端 + worker"仓库** —— worker 脚本 `Invoke-CgmdMailbox.ps1`
  和协议实现 `core/hub_mailbox.py` 全账号只此一份；`hub/mailbox` 台账也只在这里。
* 另外 7 个仓库**没有自己的客户端**（`tools/desk.py` 不在它们任何分支上），
  但只要台式机把它们写进 `peer_repos`，它们就能被侍候：
  分支上放 `inbox/<id>.json` → 台式机取走 → 回执落在 `hukeying85-ux/0fuye` 的 `hub/mailbox`。
* `JevHarness` 的 `hub/mailbox` 只有 `inbox/`，没有 `outbox/`：它是"对端"形态，
  回执不会写回它自己那儿，必须去 `0fuye` 读。

## 三、台式机侧配置

`C:\cgmd\0fuye\skills\cgmd-hub\config\cgmd_hub.local.json`（由 `deskfix` 作业远程写入）：

```json
"peer_repos": [
  "hukeying85-ux/JevHarness",
  "hukeying85-ux/0fuye#arena/7ed6241a-0fuye",
  "hukeying85-ux/leanrea",
  "hukeying85-ux/EAgentX",
  "hukeying85-ux/FDE-the-Guidance-Book-of-Forward-Deployed-Engineer",
  "hukeying85-ux/skills",
  "hukeying85-ux/mu",
  "hukeying85-ux/AgentArena"
]
```

`Get-PeerRefs` 对每个条目除了它自己的 ref，还会 `ls-remote --heads <url> refs/heads/arena/*`
把该仓库**所有** arena 分支都加进来 —— 这就是"全分支"的来源。合计需要盯的 ref 数：

| 仓库 | 扫描的 ref |
| --- | --- |
| `0fuye` | `arena/7ed6241a-0fuye` + 16 个 `arena/*`（含 4 个 `*-jobs`） |
| `leanrea` | 26 |
| `EAgentX` | 3 |
| `FDE…` | 1 |
| `JevHarness` | `hub/mailbox` + 5 |
| `skills` | 2 |
| `mu` | 1 |
| `AgentArena` | 4 |
| **合计** | **约 66 个 ref** |

## 四、66 个 ref 必须"浅抓 + 过滤"

第一次把 `peer_repos` 从 2 个扩到 8 个时，worker 对**每个 ref 各做一次全量 fetch**：

* `leanrea` 单分支 tip 就 **289 MB**（仓库总大小 3.6 GB），26 个分支 ≈ **7.5 GB/轮**；
* 一个轮询周期被 `Invoke-Captured -TimeoutSeconds 5700` 切死，队列后面所有单子全堵住；
* 大 pack 在桌面网络上还会直接失败：`RPC failed; curl 56 schannel: server closed abruptly`。

修复（提交 `2ca0880`，已部署到台式机固定分支 `arena/4dd6f102-0fuye`）：

| 改动 | 效果 |
| --- | --- |
| 每个对端**一次** fetch，`--depth 1 --filter=blob:none` | leanrea 26 个分支 **390 KB / 1 s**（实测），只拿 commit + tree |
| `inbox/*.json` 用到时懒加载单个 blob | 只下载真正要看的那几 KB |
| 分支清单按 `peer_refresh_minutes`（默认 5）缓存 | 8 个 `ls-remote` 不再吃掉 60 s 轮询 |
| 本分支回执在扫对端**之前**先推送 | 对端再大也拖不慢本分支的回执 |
| `--filter=blob:limit=4k`（不是 `blob:none`） | 只跳过模型级大 blob；`blob:none` 连 inbox 那几百字节的请求也省了，fetch-by-URL 没有 promisor remote，`git show` 取不回来 → `peer request JSON could not be parsed`（2026-12-08 14:37 实测）。`blob:limit=4k`：leanrea 26 分支 **962 KB / 3 s** |
| `-c http.lowSpeedTime=30`（`fetch` 与 `ls-remote` 都带） | 慢链路直接超时失败，而不是挂死整个周期 |
| `peer_cycle_seconds`（默认 120）整轮预算 + 轮转 | 最久没扫的仓库先扫，预算用完剩下的记为 `deferred` 排到下一轮 |
| tracking ref 用配置里的稳定序号 | 轮转不会把对端换到另一个 ref 上重复下载 |

## 五、其他仓库怎么"用起来"

一个外部仓库（例如 `leanrea` 的会话）只需要：

```bash
# 在它自己的 arena 分支上放一封请求
mkdir -p inbox && cat > inbox/$(date -u +%Y%m%dT%H%M%S)-a1b2.json <<'JSON'
{"schema":"cgmd.mailbox.request.v1","id":"…-a1b2","kind":"ping","from":"leanrea/arena/xxx"}
JSON
git add inbox && git commit -m "mailbox: ping" && git push origin HEAD
# 回执去 0fuye 取（不要在 leanrea 等）
git clone https://github.com/hukeying85-ux/0fuye.git /tmp/desk
cd /tmp/desk && git fetch origin hub/mailbox && git show FETCH_HEAD:outbox/<id>.json
```

想让它像 `0fuye` 一样有 `desk.py run/wait/show` 体验，就把 `tools/desk.py` +
`core/hub_mailbox.py` 复制到**那个仓库自己的**分支上（跨仓库不能代推，需由该仓库的会话自己提交）。

## 六、现在的边界

* `:8765` 局域网桥是**手动启动**的（`Invoke-CgmdBridge.ps1`），`deskfix`/`sync`/watchdog
  都不会拉起它；`allow_shell:false` 也挡住了远程 `shell`。跨网段访问只能走信箱。
* 沙箱不在 Tailscale 网内，直连 `100.84.137.117` 必然超时 —— 这不是台式机宕机的证据。


## 七、验证记录（2026-12-08 14:42，真机）

`deskdiag 20261208T064219-179d` → `status ok`，**3.99 s** 跑完，`peers` 8 条全绿：

| 对端 | refs | 状态 |
| --- | --- | --- |
| `hukeying85-ux/0fuye#arena/7ed6241a-0fuye` | 16 | `ran 1`（当场跑掉一封 deskdiag） |
| `hukeying85-ux/leanrea` | 26 | `empty`（能扫、无单） |
| `hukeying85-ux/JevHarness` | 6 | `empty` |
| `hukeying85-ux/AgentArena` | 4 | `empty` |
| `hukeying85-ux/EAgentX` | 3 | `empty` |
| `hukeying85-ux/skills` | 2 | `empty` |
| `hukeying85-ux/FDE-the-Guidance-Book-of-Forward-Deployed-Engineer` | 1 | `empty` |
| `hukeying85-ux/mu` | 1 | `empty` |

合计 **59 个 ref**，整轮（含 job 执行）4 秒。`doctor`: `alive:true`、`can_serve_every_branch:true`、
`queued_on_desk:0`、`verdict: every branch can queue work`。

对照事故期：同一份扫描在 2026-12-07 需要 >95 分钟（被上限切死）且 6/8 仓库 unreachable。
