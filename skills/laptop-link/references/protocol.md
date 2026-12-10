# 信箱协议（client/worker 都要懂的最小集）

## 分支分工

| 分支 | 谁写 | 内容 |
|---|---|---|
| `arena/4dd6f102-0fuye`（pinned） | 会话 + 机器 | worker 代码 + 心跳 / 自愈 / 回执发布 |
| `arena/<id>-jobs`（每会话一条） | 会话 | 该会话排的工单（job JSON） |
| `hub/mailbox` | 机器 | worker 报告 `hub_mailbox.json`（inbox/outbox/recent） |
| `hub/watchdog` | 云端 watchdog | `desk_watchdog.json` 报告历史 |

派单 = 往自己会话的 `-jobs` 分支写一个 job 文件；worker 每 60 秒扫**所有** `arena/*`，
每个 ref 一次最多拿 1 单（Budget=1），按 id 时间戳最老的先跑；回执按 job id 写回 outbox，
`desk.py show <id>` 可查。

## job / receipt 长什么样

job（`schema: cgmd.mailbox.request.v1`，实例如 `20261029T112426-ff69`）：

```json
{"id": "20261029T112426-ff69", "kind": "ping", "args": {}, "timeout_s": 300,
 "from": "user", "host": "e2b.local", "created_at": "2026-10-29T11:24:26+0000", "note": ""}
```

receipt：`{id, kind, status, summary, finished_at, detail?}`，
status 只认 `ok / fail / unsupported / timeout / lost`。

验真规矩：不看 ok 看证据——video 回执的 `command` 必须出现 `--image`（否则就是没吃图白跑）；
`unsupported: unknown kind` = worker 太旧没加载该 kind。

## 活没活三证据（全超 75 分钟 = 睡了）

1. `results/status/hub_heartbeat.json`（`cgmd.heartbeat.v1`：host/state/branch）
2. worker 报告（`hub_mailbox.json`：state ran + recent）
3. 机器自己的提交（subject **行尾** `[desktop hub]$`——行尾锚定，文中提到不算）

找"哪台机器"看 `desk_selfheal.json` 的 `host` + `branch`（心跳文件会被合并拷贝到处都是）。

## 单写者文件（第二台 worker 会撞车的根源）

`hub_heartbeat.json`、`desk_selfheal.json`、`hub_mailbox.json` 都是固定路径单写者：
两台机器同时轮询 = 抢单双跑 + 互盖证据。所以 pinned 分支同一时间只许一台 worker（交接见 runbook）。

## 同 LAN 快路（可选）

台式机 `:8765` LAN bridge（`core.desk_bridge`，token 鉴权，ping/smoke，<1 秒），
笔记本在同一局域网才能用；云端永远不通。默认走 git 信箱即可。

## 跨平台 worker（macOS/Linux 想自己跑活）

worker 只是个循环：fetch → checkout pinned → 扫 jobs → 跑 kind → 发布回执 + 心跳。
协议全在上面了，按它实现即可；官方 PS1 worker 是 Windows-only。
