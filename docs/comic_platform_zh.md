# 漫剧平台选型（2026-12-02 重选，星数为 GitHub API 实测）

## 0. 为什么要重选

先前的 AnimateDiff 短片被判不合格：2 秒、16 帧、无对白、角色不固定。它证明的是
"管线通"，不是"漫剧"。这次不再自己拼管线，改部署现成的平台级项目。

## 1. 候选（按星数，`gh api repos/<repo>` 实测）

| 仓库 | 星 | 许可 | 语言 | 最近推送 | 本地 ComfyUI | 形态 |
|---|---:|---|---|---|---|---|
| **HBAI-Ltd/Toonflow-app** | **23 476** | MIT | TypeScript | 2026-11-27 | ✅ 明确支持（在线 API / 第三方 API / 本地大模型 / ComfyUI 四选） | 无限画布工作台：剧本 → 分镜 → 3D 白模预演 → 按镜头生成 → 合成 |
| chatfire-AI/huobao-drama | 18 165 | CC BY-NC-SA 4.0 | TypeScript | 2026-12-01 | 未见 | 短剧生成平台，许可禁止商用 |
| Forget-C/Jellyfish | 7 515 | Apache-2.0 | Python (FastAPI+React) | 2026-11-28 | 未见（README 只提"模型卡片"） | 分镜画布 + 候选帧对比 |
| dramaclaw/dramaclaw | 7 279 | Elastic-2.0 | Python | 2026-12-02 | ✅ 网关带 ComfyUI 适配器 | 剧本 → 成片的工业流水线，主链默认走官方付费模型 |
| Comfy-Org/ComfyUI | 149 584 | GPL-3.0 | Python | 2026-12-02 | 本体 | 引擎，不含"漫剧"编排 |
| ZHO-ZHO-ZHO/ComfyUI-Workflows-ZHO | 8 004 | GPL-3.0 | — | 2024-12-20 | 现成工作流合集 | 需要自己串成漫剧 |
| HVision-NKU/StoryDiffusion | 6 506 | Apache-2.0 | Python | 2024-09-26 | 有 ComfyUI 节点 | 一致角色连环画，停更 |

参考：OpenMontageInc/OpenMontage 84 981 星（AGPL-3.0），但它的动态镜头靠 Veo/Kling
等**付费**模型，要 coding agent 驱动，等于要 Token，不符合零 Token 约束，排除。

## 2. 结论：Toonflow（23 476 星，MIT）

理由只有三条，但每条都硬：

1. **星数最高的"漫剧"专门工具**，MIT 许可（可商用、可改）。
2. **原生支持把本地 ComfyUI 当模型后端** —— 这正是你说的"用 ComfyUI 的工作流"。
3. **Windows 原生可跑**：官方给 EXE 安装包、Docker、以及 Bun 源码三种方式，
   固定端口 `3000`，自带 FFmpeg。台式机（Win10 + RTX A4000 16 GB）满足要求。

### 必须说清的边界

* Toonflow **自己不含生成式模型**。它不填 API Key 就只是空工作台；画面必须来自
  本地 ComfyUI（我们自己装、自己跑，零 Token）或付费 API。
* 它是**工作台**（浏览器里点），不是 `--prompt` 一条命令出片的 CLI。
  要做到"派单 → 出片 → 传网盘"，需要我们把 ComfyUI 那一侧做成可被 Toonflow
  调用的 API 工作流，它再按镜头调用。
* 3000 端口**没有登录鉴权**。只在台式机本地或 tailscale 内网开，不往公网放。

## 3. 部署路径（零人工，走已有的派单通道）

```
我 push 代码 → Actions 推给台式机轮询的分支 → 台式机执行 toonflow 任务
   1. 装 Bun（若缺）
   2. git clone --depth 1 Toonflow-app → F:\apps\Toonflow\repo
   3. bun install && bun run build:server
   4. 起 3000 端口，HTTP 探测页面确实是 Toonflow（不是别人的服务）
   5. 装 ComfyUI + 本地模型（复用 F:\cgmd\models 里已有的权重）
   6. 生成一段测试片 → 回执 + mp4 → 上传 Google 云端硬盘
```

旧的 `docs/toonflow_deploy_zh.md` 是 2026-10-30 写的**需人工粘贴一次 PowerShell**
的版本；这次改成走 `desk.py run toonflow`，人不用碰键盘。
