# Arena Console 2.0

**与 `arena-desk/workbench.py` 完全独立的第二个工作台。** 不引用它一行代码、不复用它的 UI、
不再监听 17865。旧的那个已经停掉，也不注册开自启。

```bash
python3 console/run.py                      # 127.0.0.1:17900
python3 console/run.py --host 0.0.0.0       # 让手机/预览能打开
python3 console/tests.py                    # 10 个测试
```

## 和旧工作台的区别

| | arena-desk/workbench.py | console/ |
|---|---|---|
| 结构 | 单文件 981 行，HTML 字符串内嵌在 Python 里 | 三层：`data.py`（取数）/ `server.py`（JSON API）/ `assets/index.html`（前端） |
| 导航 | 顶部 9 个 tab，切页重排整块 DOM | **左侧图标栏 + hash 路由 + 命令面板（⌘K）** |
| 主题 | 浅/深两套 | 单套深色，琥珀色强调 |
| 技能 | 只读本分支 `arena-desk/skills/` | **扫全部远端分支**，每份取最新，带 commit 溯源 |
| 导出 | 无 | `/api/bundle` 一次导出全部 SKILL.md 全文 + 提示词台账 |
| 测试 | 11（含 ps1 纯 ASCII） | 10（数据层 + 真起 HTTP 打接口 + 防目录逃逸） |
| 端口 | 17865 | 17900 |

## 七个页面

总览 / 技能库 / 未收尾 / 对话台账 / 尺寸规矩 / 远程排障 / 推送到硬盘

## API

| 路径 | 内容 |
|---|---|
| `GET /api/overview` | 会话/工单/回执/技能数、kind 与状态分布、HEAD |
| `GET /api/skills` | 技能清单（不含全文） |
| `GET /api/skill?name=x` | 单个技能全文（含 frontmatter） |
| `GET /api/bundle` | `arena.skills.bundle.v1`：全部技能全文 + 提示词台账 |
| `GET /api/bundle?name=x` | 单个 SKILL.md 的原始 markdown |
| `GET /api/open` | 「说过没做完」清单，从台账与未回执工单推导 |
| `GET /api/receipts` | 711 条回执索引（可按 kind/status 过滤） |
| `GET /api/last-success` | 每类任务最后一次成功 / 失败 —— 判断「坏了多久」 |
| `GET /api/repair-plan` | 把坏掉的东西排成修复队列 |
| `GET /api/grants` | 当前有效的遥控票据（可过期） |
| `GET /api/procedure?name=remote-fix` | 远程修复模块全文 |
| `GET /api/sessions` `/api/prompts` | 原始台账 |

## 为什么技能要跨分支扫

历史会话的技能散在不同分支上，只看当前分支会漏：

- `skills/xiaohongshu-pdf/SKILL.md` → 只在 `arena/6d1134b9-0fuye`（2026-11-01）
- `skills/laptop-link/SKILL.md` → 只在 `arena/4dd6f102-0fuye`（2026-12-06）
- `skills/cgmd-hub/` → 主分支系列，台式机信封与 GROMACS

`data.collect_skills()` 用 `git ls-tree` + `git log -1 --format=%cs` 逐分支取最新一份，
所以页面上每张卡都带日期和 commit，可以追溯它从哪来。

## 回执索引

`arena-desk/data/receipts-index.json`（296 KB，711 条）由
`python3 arena-desk/scripts/index_receipts.py` 从 `hub/mailbox` 生成。
回执正文含 `logs_tail`，单条可到 100 KB，全量入库会把仓库撑爆，所以只索引
「做成了没有」需要的字段；要看细节用 `git show origin/hub/mailbox:outbox/<id>.json`。

`python3 arena-desk/scripts/last_success.py` 是同一份数据的表格视图。

## 红线

1. 只读仓库里已有的证据文件，不编数字；取不到就显示 `—`。
2. 不对外发送任何东西；导出只落本地 JSON / markdown。
3. 不注册开机自启。
