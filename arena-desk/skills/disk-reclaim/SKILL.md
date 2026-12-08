---
name: disk-reclaim
description: 台式机盘紧张的只读盘点与分级清单：哪些能安全删、哪些要先归档再删、哪些碰都不能碰。绝不直接删除。用户说「释放空间」「哪些大文件能删」时用。
---

# 台式机空间回收（只读 → 分级 → 人批准）

## 先记住三条

1. **先盘点，再决定，最后才删**。删除属于「结构性操作」，必须人工批准。
2. `F:` 盘是跑数据的地方，`C:\cgmd\0fuye` 是值守的 clone。**不要动 clone 里的任何文件**。
3. 任何一个 `.cpt` 都可能是正在跑的断点续跑文件——删了等于把几小时的模拟作废。

## 一条命令盘点

```bash
# 只读：盘余量、目录体积、按大小排序前 N（台式机在线时）
python3 tools/desk.py run files --timeout 600 --json '{"action":"survey"}'
```

回执落在 `hub/mailbox:outbox/<id>.json`，工作台「台式机空间」tab 会读它。
台式机不在线时，这一单会排队等它醒，不丢。

## 分级规则（按这个顺序判断）

| 级别 | 典型内容 | 处置 |
|---|---|---|
| **safe 安全删** | `%LOCALAPPDATA%\ms-playwright\*`（可重装）、`~/.cache/pip`、`__pycache__`、`.pytest_cache`、`venv` 重建、`F:\cgmd\runs\*` 里**已完成且已回传**的任务目录 | 直接删，删完能重建 |
| **archive 先归档再删** | 模型权重（`F:\cgmd\models\*`，动辄几 GB）、`.xtc/.trr` 轨迹 | 先确认 `results/status/gmx_smoke.json` 之类的结果已回传，再考虑归档到移动盘 |
| **keep 别碰** | `results/` 下的 summary/figures、`skills/cgmd-hub/state/`、`config/*.local.json`、任何 `*.cpt`、正在跑的任务目录 | 删了要重跑或丢凭据 |

## 已经知道的三个「白占地方」

来自项目记录，不是猜的：

1. **Playwright 浏览器**：`C:\Users\BNI\AppData\Local\ms-playwright\` —— 2026-12-08 的回执
   显示 `chrome-headless-shell-win64` 目录不存在但模块在，重装一次就是几百 MB。
   `python -m playwright install` 可以随时重建，属 safe。
2. **torch / CUDA wheel 缓存**：`deploy_video.py` 走 `--find-links <本地缓存>` 装 torch，
   下过 2.4 GB 的 cu121/cu124/cu126 多份 wheel。装完的缓存属 safe（想省时间就留最新一份）。
3. **ComfyUI 模型**：`F:\cgmd\models\ComfyUI\models\` —— SDXL 底座 6.9 GB 量级，
   属 archive：先 `desk.py run comfy --json '{"action":"survey"}'` 看清装了什么再用，别盲删。

## 用现成工具做重复文件

`qarmin/czkawka`（35.9k★，原生 Windows）是这个场景最稳的：

```
czkawka_cli dup -d F:\cgmd\runs -e F:\cgmd\models -m 10      # 只扫描，不删
czkawka_cli big -d F:\ -n 40                                  # 最大的 40 个
```

**只允许跑到「列出清单」这一步**。清单交给用户过一遍，再决定删哪些。

## 汇报格式

```
| 路径 | 体积 | 分级 | 理由 | 能重建吗 |
```

最后一行必须写：本次盘点**未删除任何文件**，以及释放潜力合计多少 GB。
