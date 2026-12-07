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

## 4. 已经写好的东西（2026-12-02）

| 文件 | 作用 |
|---|---|
| `skills/cgmd-hub/scripts/deploy_toonflow.py` | 五个阶段：`bun` → `repo`（浅克隆）→ `deps`（`bun install --frozen-lockfile`）→ `build`（`bun run build:server`）→ `start`（脱离进程 + 探测 3000） |
| `Invoke-CgmdMailbox.ps1` 里的 `Invoke-JobToonflow` | 新 kind `toonflow`，actions `auto|survey|install|start`，只允许启动这一个脚本 |
| `tests/test_deploy_toonflow.py`（22 条）+ `tests/test_toonflow_kind.py`（7 条） | 锁住可续跑、可失败、端口不自称 |

设计上几个刻意的选择：

* **每阶段一个磁盘标记**（`package.json` / `node_modules` / `build/server/index.js`），
  所以 `bun install` 跑不完的那一单会写 `deferred`，下一单从断点接着跑，不重下。
* **3000 端口必须自证**：探测页面里出现 `toonflow` 才算我们的；被别的程序占着时
  回执明确写 "port 3000 is taken by something that is not Toonflow: <证据>"。
* **服务脱离父进程**（Windows 下 `DETACHED_PROCESS | NEW_GROUP | NO_WINDOW`），
  派单结束、面板重启都不影响它；pid 和日志路径写进 `toonflow-state.json`。
* **不往 checkout 里写**：源码在 `F:\apps\Toonflow\repo`，bun 在 `tools`，
  日志在 `logs`，缓冲在 `F:\cgmd\toonflow`。

## 5. 真正出片还差什么（说清楚，不画饼）

Toonflow 起来之后，画面要靠**本地 ComfyUI**。这一步还没做，顺序是：

1. 装 ComfyUI（`F:\apps\ComfyUI`），复用 `F:\cgmd\models` 里已有的 SD1.5 / VAE；
2. 把"校园漫剧"的工作流（角色设定 → 分镜 → 逐镜出图 → 字幕 → 合成）做成
   ComfyUI API 工作流；
3. 在 Toonflow 里把模型通道指到 `http://127.0.0.1:8188`；
4. 30 秒样片（角色 + 对白字幕 + 中文配音）→ 回执 → 上传 Google 云端硬盘。

前三步能做成无人值守；第 4 步的"对白/配音"要中文 TTS，我打算用离线方案，
不接任何付费 API。

## 6. 实测部署（2026-12-02，派单 `20261202T090033-6140`）

`status: ok`，**1901.86 s**，全程无人：

| 阶段 | 结果 | 耗时 |
|---|---|---|
| survey | bun missing, repo no, deps no, build no, port 3000 closed, 1297.6 GB free | 0.8 s |
| install · bun | `1.4.5`（GitHub release 的 zip 里取出 `bun.exe`，再验 `--version`） | 21.9 s |
| install · repo | 浅克隆 `HBAI-Ltd/Toonflow-app` → `F:\apps\Toonflow\repo` | 11.1 s |
| install · deps | `bun install --frozen-lockfile` | **1555.7 s** |
| install · build | `bun run build:server`，产出 `build/server/index.js` | 304.6 s |
| start | 脱离进程起 `bun run start:server`，探测到页面标题 `Toonflow` | 7.5 s |

**脱离验证**：派单结束 8 分钟后再派 `survey`（`20261202T093432-307d`，0.78 s）：

```
toonflow survey: bun 1.4.5, repo yes, deps yes, build yes, port 3000 Toonflow, 1295.5 GB free
```

说明服务不是"派单期间临时起的"：它是独立的 `bun` 进程，面板重启、派单结束都不影响。

访问地址：台式机本机 `http://127.0.0.1:3000/`；tailscale 内网 `http://100.84.137.117:3000/`
（后者需你在自己的设备上验证——我这边不在你的 tailnet 里，不能替你确认）。
3000 端口无登录鉴权，别往公网放。

## 7. 本地 ComfyUI 已装好（2026-12-02，派单 `20261202T160156-9f03`）

`status: ok`，265.38 s：

| 阶段 | 结果 |
|---|---|
| repo | ComfyUI 浅克隆（第一单已下好，本单 `present`） |
| deps | `pip install -r requirements.txt`，**一次成功**（pypi.org，显式 `--index-url`） |
| torch | 装完复查 **`2.14.1+cu126, cuda=True`** —— 约束文件把 CUDA 版钉住了，没被换成 CPU 版 |
| models-config | `extra_model_paths.yaml` 指向 `F:\cgmd\models\ComfyUI\models`（不复制权重） |
| start | **ComfyUI 0.47.0** 在 8188 上自证（`/system_stats`） |
| image | `cgmd-test_00001_.png`，**327 877 B，54.3 s**，`v1-5-pruned-emaonly.safetensors` |

产物副本：`media/comfy/local-test-01.png`（回执里 `png_base64` 直接解码，未重编码）。

前三次失败都记在提交信息里，各自对应一个真实缺陷：

1. `20261202T154623-82cc`——pip 没传 `--index-url`，读了 pip.conf 里配的镜像，
   报 `No matching distribution found for comfyui-frontend-package==1.60.3`，
   而 pypi.org 明明有 1.60.3；
2. `20261202T155338-2f9c`——放松版本后遇到 `Expected sha256 … Got …`，
   即下载被截断（这条链路每连接限速、会重置）；
3. `20261202T160156-9f03`——改成每个索引先吃缓存、再 `--no-cache-dir` 重试一次，
   三个索引都失败则退到"只装 API 所需"的 `.cgmd-requirements-api.txt`（本次没用上）。

## 8. 还差最后一段：30 秒校园漫剧

ComfyUI 现在能按提示词出图（上面那张就是），但"漫剧"还需要：
固定角色 → 8 个镜头 → 中文字幕 → 中文配音 → ffmpeg 合成。

配音走 **piper**（1.8.0，本机 onnxruntime，`zh_CN-huayan-medium` 63 MB 中文音色），
字幕烧录用 `F:\cgmd\models` 旁边已有的 ffmpeg，全程不碰任何在线服务。
这一步写成 `render_drama.py` + `drama` kind，接在同一套派单通道上。
