# 台式机空间：能删什么、不能删什么

> 目标机 `DESKTOP-IEUDGS5`：Win10 + RTX A4000 16 GB + 48 核。
> 盘点日期 2026-12-08。**本文只出清单，没有删除任何文件。**
> 删除属于「结构性操作」：必须你点头，并建议一次只删一类。

## 0. 先跑一次只读盘点

**推荐：在台式机上跑 `disk_audit.ps1`**，它会真的列出最大的文件并分级：

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File arena-desk\scripts\disk_audit.ps1
# 报告写到 arena-desk\data\disk-audit-<时间>.md / .json
```

它只信文件本身能验证的事实：缓存目录、安装包、WSL 的 vhdx、
`.cpt/.edb/results/config` 一律硬拦截。**只有白名单目录里的 SAFE 行会被删**：

```powershell
... -Apply -WhatIf     # 预览
... -Apply             # 真删，逐条写日志
```

`desk.py run files --json '{"action":"survey"}'` 仍然有用，但它只报**盘余量**，
不列大文件（它是 F 盘迁移用的，不是清理工具）。2026-12-08 的实测就来自它。

回执在 `hub/mailbox:outbox/<id>.json`，工作台「台式机空间」tab 会读它。
台式机不在线时单子排队等它醒，不丢。

## 1. 安全删（可随时重建）

| 路径 | 大概体积 | 为什么安全 | 怎么重建 |
|---|---|---|---|
| `C:\Users\BNI\AppData\Local\ms-playwright\` | 300 MB – 600 MB | 只装浏览器内核；2026-12-08 的回执显示目录与实际版本不一致，本来就该重装 | `python -m playwright install chromium` |
| `%LOCALAPPDATA%\pip\Cache`、`~/.cache/pip` | 200 MB – 1 GB | pip 下载缓存 | 自动重建 |
| 仓库内 `__pycache__`、`.pytest_cache`、`.ruff_cache` | < 100 MB | 编译缓存 | 自动重建 |
| `F:\cgmd\runs\<已完成任务>\` 的临时件（`*.part`、`.ranges.json`） | 视任务 | 下载分片记账文件，任务完成后无用 | 重下即可 |
| `C:\Windows\Temp`、`%TEMP%` 下本项目产生的日志 | 几十 MB | 日志 | — |

## 2. 先归档再删（有价值，但能搬走）

| 路径 | 大概体积 | 必须先确认 |
|---|---|---|
| `F:\cgmd\models\ComfyUI\models\checkpoints\` | SDXL 底座 6.9 GB 量级 | `desk.py run comfy --json '{"action":"survey"}'` 看清单；只在不再出图时才归档 |
| `F:\cgmd\models\` 里旧的 diffusers 副本 | 1.7 GB / 份 | `deploy_video.py` 只在单文件加载失败时才下它；能用单文件就别留 |
| CUDA torch wheel 缓存（多份 cu121/cu124/cu126） | 2.4 GB / 份 | 留**最新**一份，其余删；重装要走断点续传，很慢 |
| `.xtc / .trr / .edr` 轨迹 | 每个任务几百 MB – 几 GB | 先确认 `results/cgmd/<task>/summary_metrics.json` 已回传 git |

## 3. 碰都不能碰

| 路径 | 原因 |
|---|---|
| `C:\cgmd\0fuye\skills\cgmd-hub\state\` | 心跳、锁、mailbox 记账；删了会重复跑单 |
| `C:\cgmd\0fuye\skills\cgmd-hub\config\*.local.json` | 本机凭据与分支配置 |
| `results\status\*.json` | 台式机与外部唯一的握手证据 |
| 任何 `*.cpt` | 断点续跑文件，删了等于作废几小时模拟 |
| 正在跑的 `F:\cgmd\runs\<任务>\` | 同上 |

## 3.5 找大文件的开源工具（2026-12-08 实测星数）

| 工具 | 星 | 用途 | 安全提示 |
|---|---|---|---|
| `qarmin/czkawka` | 35.9k | 重复文件 / 相似图 / 空目录，原生 Windows | 它会真删；只跑 `dup` / `big` 列清单 |
| `windirstat/windirstat` | 4.7k | 树图看谁占地方，只读 | 不负责清理 |
| `bleachbit/bleachbit` | 7.7k | 系统缓存/日志清理 | 有会清登录态的选项，逐项看，别全选 |
| `bootandy/dust` | 12.9k | `du` 的替代，WSL 里看目录树 | `/mnt/c` 的体积别算进 WSL |

## 4. 重复文件：只扫描不删

```
czkawka_cli dup -d F:\cgmd\runs -m 10        # 只列清单
czkawka_cli big -d F:\ -n 40                 # 最大的 40 个
```

`qarmin/czkawka`（35.9k★）是原生 Windows 工具，也有 GUI。**跑到列清单这一步就停**，
清单给你过一遍再决定。

## 5. 现在的已知结论（不算推测的部分）

- Playwright 是坏的（回执明确写了 `Executable doesn't exist ... chrome-headless-shell`），
  重装一次既修功能又释放旧版本残留。
- 磁盘余量上一次有记录的是 `F:` 剩 **1.29 TB**（`docs/plan-animate-stickers.md`，2026-12-05）。
  当前余量**未验证**，要跑 §0 才知道。

## 6. 汇报格式

```
| 路径 | 体积 | 分级 | 理由 | 能重建吗 |
```

最后一行固定写：**本次只盘点，未删除任何文件；释放潜力合计 ≈ X GB**。
