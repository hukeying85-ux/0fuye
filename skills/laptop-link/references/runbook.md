# Runbook：睡了 / 交接 / 403 / 验真

## alive:false 三步（和台式机同一套）

1. 照常 `run` 排队——单子在邮箱里等，醒了就跑，不丢。
2. 跑一次自愈（只一次，别重复排）：`python -m core.desk_watchdog heal`
   （排一个 deskfix + 放一个 heal 请求 + 必要时手机通知）。
3. 10 分钟还没醒 = 真关机 / 真休眠，网线另一头叫不醒，只能按电源。
   登录后 60 秒内自动恢复轮询，排队的单子接着跑。

修不动时的固定修序列（JevHarness 实测）：`deskdiag` → `deskfix` → `sync` → `selfcheck`。

## 两台机器交接（单 worker 铁律的操作版）

1. 先停旧的：在旧机器本机任务计划里把 `CGMD-Hub-Poll` **和** `CGMD-Hub-Watchdog`
   都禁用（只停 poll 没用，watchdog 会自己补注册）。旧机器已关机则跳过。
2. 再起新的：在新机器跑 `Register-LaptopTasks.ps1`（或确认两任务已启用）。
3. 验证交接：等约 3 分钟，`doctor` 的 `host` 稳定是新机器名，
   且 `[desktop hub]` 提交不再来自旧机器。
4. 撞车 detection：`host` 在两台机器名之间来回跳，或同一 job 出现两次执行痕迹 →
   有一台没停干净，去本机任务计划确认两任务都禁用。

## HTTP 403 不是掉线

云端会话的 GitHub token 只对当前会话仓库可写；在 JevHarness 等非 0fuye 会话里
往 0fuye 推送派单会 `403 Resource not accessible by integration`——这是平台跨仓隔离，
严禁误判为机器掉线，更不许因此向用户要 token。换 0fuye 会话或笔记本本机派单即可。

## 回执验真

- video/comfy：回执 `command` 必须出现 `--image`（或对应输入），没有 = 没吃输入白跑，不算成功。
- `unsupported: unknown kind` = worker 太旧没加载该 kind。
- 查单：`desk.py show <job-id>`；查历史：`python -m core.desk_watchdog show`；
  清已答：`desk.py clean`。

## 证据链速查

| 看什么 | 命令 / 位置 |
|---|---|
| 机器在哪 / 活没活 | `desk.py doctor`（`desk_branch` / `alive` / 三个 age / `host`） |
| 单子回来了没 | `desk.py show <id>` / `desk.py ls` |
| 自愈历史 | `python -m core.desk_watchdog show` |
| 机器修了啥 | 分支上 `desk_selfheal.json`（`repaired` 非空 = 动过手） |
