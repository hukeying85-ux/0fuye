# 一粘即用：发给笔记本本机 agent 的启动提示词

（云端场景）把下面整段发给用户，让他在笔记本本机的 agent（Claude Code 等）里粘贴。
先 clone 好仓库再发，或让 agent 自己 clone。

```text
你现在要把这台 Windows 笔记本打进 0fuye 的 git 信箱环路（和 DESKTOP-IEUDGS5 同一套机制）。

固定常量：仓库 https://github.com/hukeying85-ux/0fuye.git，分支 arena/4dd6f102-0fuye，
本机目录 C:\cgmd\0fuye。

第 1 步（client，先做）：clone pinned 分支，跑 `python tools/desk.py doctor`，
确认能读出 desk_branch + alive。
第 2 步（验环路）：`python tools/desk.py run ping --timeout 300`，
拿到 status ok 的回执（`show <job-id>` 可查）。若 alive:false，先排队再按 skill runbook 处理，
不要反复重排。
第 3 步（worker，如用户明确要笔记本自己跑活才做）：管理员 PowerShell 跑
skills\laptop-link\scripts\Register-LaptopTasks.ps1（幂等），等 2 分钟确认 doctor 的 host
变成这台机器。注意单 worker 铁律：如果台式机正在轮询，先问用户做交接，不要两台同时开 poll。

规则：
1. 不要切分支、不要 deskfix branch=，分支永远是 arena/4dd6f102-0fuye。
2. 不要手改 hub_mailbox.json / hub_heartbeat.json。
3. 不要索要 GitHub token；需要凭证时走仓库自带 bootstrap 的本地输入。
4. 汇报用三种状态词：代码已提交 / 已部署 / 已加载并实测，不要混用。
5. 完成后明确输出：执行了哪些命令、哪些验证过了、client/worker 各是什么状态、下一步建议。
```
