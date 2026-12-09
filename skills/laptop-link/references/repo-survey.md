# 全仓全分支普查（2026-12-06，51 仓 111 分支）

方法：`git ls-remote --heads` 取全部分支头（leanrea 28、0fuye 17、JevHarness 7、
AgentArena 5、EAgentX 4、skills 3、mu 2、FDE 2，其余 43 仓各 1 头，合计 111），
逐个拉 recursive tree，两轮关键词筛（SKILL 形态 + 连接机制），命中文件逐一核对。
111/111 成功，零失败。

## 结论（本 skill 内容来源）

| 来源 | 取了什么 |
|---|---|
| 0fuye@arena/4dd6f102-0fuye（canonical，@a844c73） | 全部机制：pinned 分支、doctor/watchdog、两任务注册、75 分钟规则、自愈报告定分支。17 个头里唯一集齐 14 个 worker 文件的（含 desk-watchdog.yml、docs/desk_link_zh.md、双 Register）；7a7d9004 同 14 件（已合流），其余分支都是它的严格子集（旧 worker，无 watchdog/文档），-jobs/hub/* 分支只带信箱 JSON。 |
| JevHarness（7 头） | client 模式 precedent（本地笔电终端直派 hub/mailbox）、修序列 deskdiag→deskfix→sync→selfcheck、403 跨仓隔离说明、LAN :8765 快路。注意它引用的 32cd 分支已过期，以本 skill 的 pin 为准；hub/mailbox 上 42 个 inbox 是历史工单样本。 |
| social-auto-upload | bootstrap-prompt 形态（本 skill 的 bootstrap-prompt.md 照此写的）。 |
| DeepTutor skill-creator、goutoujunshi、awesome-claude-skills、DesktopCommanderMCP、system_prompts_leaks（Claude Code bundled-skills） | skill 写法：frontmatter 是触发器、SKILL.md 精简、渐进披露、中文正文。 |
| skills 仓 harness-name-collisions.md | 命名不跟随 harness 内置命令改——本 skill 名 laptop-link 一次定死。 |

## 排除清单（扫过，无连接机制内容）

- leanrea（28 头）：图文 / 壁纸 / 漫画类 skills；arena/241ceae6 的 standby-watchdog
  是沙箱 idle 存活实验，不是机器连接。
- mu / EAgentX / AgentArena / OmniRoute / openinterpreter：各自 harness/agent 运行时，
  与 git 信箱环路无关。
- skills 仓（3 头）：通用工程 skills 合集，无 worker。
- MultiPost / herdr / no-mistakes / OfficeCLI / page-agent / cloudflare_temp_email 等：
  带 SKILL.md 但主题无关（上传 / 审计 / 办公 / 邮件）。
- 其余 fork 存档 / 导航站（awesome-*、免费 API 导航等）：main/master 单头，无命中。
- JevHarness 的 jev-harness skill：Jev 决策管线优化，与连机器无关。

## 过期陷阱（普查顺手抓到的）

1. JevHarness `skills/cgmd-desk/SKILL.md` 写死 `arena/32cd826e-0fuye`——过期。
2. cgmd-hub `SKILL.md` §0 的 2026-10-30 快照（分支 / kinds / allow_shell）——过期，看 doctor 实时值。
3. 任何写 `deskfix branch=` 搬分支的旧文档——已禁用，分支 pinned。
