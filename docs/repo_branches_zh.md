# 仓库与分支全量普查（2026-11-30T09:26:18Z）

账号 `hukeying85-ux` 共 51 个仓库：1 个自建（`0fuye`）+ 50 个 fork。
分支合计 100 条：arena/* 46、main|master 50、其他 4。

## 多分支仓库

| 仓库 | 分支数 | 分支 |
|---|---:|---|
| `0fuye` | 12 | arena/e45a6b66-0fuye, arena/e0596827-0fuye, arena/3a8e0140-0fuye, arena/6d1134b9-0fuye, arena/7ed6241a-0fuye, arena/32cd826e-0fuye, arena/41f575b6-0fuye, arena/47e29393-0fuye, arena/88ba3795-0fuye, arena/5308c7fc-0fuye, hub/mailbox, main |
| `leanrea` | 22 | arena/a19fa7ea-leanrea, arena/a323fe7e-leanrea, arena/ab98b92a-leanrea, arena/b5b0a1ef-leanrea, arena/de28dcec-leanrea, arena/ed6c462d-leanrea, arena/3ebcddc4-leanrea, arena/4ecb70f1-leanrea, arena/05f05bf8-leanrea, arena/06f0f224-leanrea, arena/065d5f74-leanrea, arena/97fb271a-leanrea, arena/241ceae6-leanrea, arena/521d9762-leanrea, arena/6467c7b2-leanrea, arena/7779dfa9-leanrea, arena/26659d1a-leanrea, arena/63459e2c-leanrea, arena/090752b9-leanrea, arena/13373733-leanrea, main, media-out |
| `JevHarness` | 7 | arena/a68e89ca-jevharness, arena/dbb45ab5-jevharness, arena/f5038599-jevharness, arena/80c9d20f-jevharness, arena/03860148-jevharness, hub/mailbox, main |
| `AgentArena` | 5 | arena/amp-prediction, arena/01a090f5-agentarena, arena/01a094c1-agentarena, arena/01a09141-agentarena, main |
| `EAgentX` | 4 | arena/d9e40fd0-eagentx, arena/94e0e2ce-eagentx, arena/0808b701-eagentx, main |
| `skills` | 3 | arena/d0c000c7-skills, arena/8aa53e4c-skills, main |
| `mu` | 2 | arena/ff671749-mu, main |
| `FDE-the-Guidance-Book-...` | 2 | arena/e6ffa903-fde-the-guidance-book-of-forwa, main |

## 全部 51 个仓库的分支数

其余 43 个仓库各只有 1 条 `main` 分支（fork 的默认分支），无额外工作分支。

## 值得注意的 4 条非 arena 分支

| 分支 | 内容 |
|---|---|
| `0fuye#hub/mailbox` | 台式机信箱总线（派单/回执） |
| `JevHarness#hub/mailbox` | 同上，对端仓库 |
| `leanrea#media-out` | 媒体中继产物（`media-raw/`，含最近一次下载记录） |
| `leanrea#main` | 含 `healing-comic` 完整技能与成品 |

## 关键发现

`leanrea` 的 `main` 分支里已有一套**跑通过的漫剧流水线**：

- `healing-comic/SKILL.md`（18.6 KB）：长文/PDF → 小红书治愈漫画全流程
- `healing-comic/scripts/`：`compose.py`（合成中文排版）、`ocr_layout.py`（OCR 版式验收）、`series_plan.py`（连载拆解）、`fetch_font.sh`
- `healing-comic/examples/pages-xhs3/复刻_轮播视频.mp4`：**10,756,698 字节、36.00 秒、H.264**（本会话实测解出 `mvhd duration=36000/timescale=1000`）
- 成品图：`pages-s01..s05` 共 50 张 1080×1447、`pages-xhs3` 复刻 9 张

这条流水线**不需要 GPU、不需要 API Key**，输出直接可发布。它比 Toonflow 更贴合"生成 AI 漫剧"的实际目标——Toonflow 只提供工作台，真正出片仍要付费模型。
