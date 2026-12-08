---
name: index
description: 首页：Arena 工作台与 skills 库的使用说明。新对话先读这里，再按需要跳进具体 skill（打通台式机 / 唤醒了笔记本 / 整理硬盘 / 出壁纸与表情包 / 释放空间）。
---

# Arena 工作台 · skills 总索引

一句话：**所有 skill 都是「复制即用」的，命令都写全了，不需要你再粘一行 PowerShell。**
每条 skill 只回答三件事：什么时候用它、怎么跑、哪些红线不能碰。

## 0. 十秒钟上手

```bash
# 工作台 v2（新，端口 17900，技能跨分支收齐 + 一键导出）
python3 console/run.py

# 旧工作台仍保留，但不再默认开
python3 arena-desk/workbench.py --open

# 想让它真的能派单
python3 arena-desk/workbench.py --allow-dispatch

# 台账过期了就重建（数据全部来自 git 信箱）
python3 arena-desk/scripts/build_ledger.py
```

工作台不联网也能开：它是 stdlib + 一个 HTML 字符串，没有 CDN、没有 npm。

## 1. skills 一览

| skill | 什么时候用 | 入口 |
|---|---|---|
| `desk-wake-on-demand` | 台式机睡了要一键唤醒（WOL + 心跳证据）；也要关掉旧 Arena Desk 的开机自启 | `scripts/wake_desktop.ps1` |
| `muse-tailscale-bridge` | 想让 Muse（同一 tailnet，现登录在手机）与台式机互相叫醒 | `scripts/muse_bridge.ps1` / `.sh` |
| `drive-organizer-monthly` | Drive 根目录又摊平了，要按 `YYYY-MM/桶/原名` 归档 | `scripts/plan_drive.py` |
| `wallpaper-4k-16x9` | 出一批 4K 桌面壁纸（3840×2160）+ 总预览图 + 上传 | `scripts/imagespec.py --kind wallpaper` |
| `sticker-square` | 出一批 1:1 表情包（1080×1080）+ 总预览图 | `scripts/imagespec.py --kind sticker` |
| `disk-reclaim` | 台式机盘满，要一份「能删 / 先归档 / 别碰」的清单 | `scripts/disk_audit.ps1` |
| `remote-access` | 远程连不上、RustDesk 网络未就绪、要 ID/新密码、装 ToDesk | `scripts/remote_setup.ps1` |
| `xiaohongshu-pdf` | PDF → 小红书分页图 + 去水印 + 文案（**默认不自动发布**） | `skills/xiaohongshu-pdf/`（在 `arena/6d1134b9`） |
| `browser`（不是 skill，是 kind） | 装可驱动的浏览器给抖音/小红书用 | `desk.py run browser`，脚本 `skills/cgmd-hub/scripts/install_browser.py` |
| `laptop-link` | 换机器/新笔记本要打进信箱环路 | `skills/laptop-link/SKILL.md`（在 `arena/4dd6f102`） |

## 2. 恒定事实（别再去探测）

- 仓库 `hukeying85-ux/0fuye`；台式机 `DESKTOP-IEUDGS5`（Win10 + RTX A4000 16 GB + 原生 GROMACS 2025.1）。
- 台式机轮询一条**固定分支**，每 60 s 一轮，扫本仓库所有 `arena/*` 分支的 `inbox/<id>.json`。
- 派单只写自己会话的 `arena/<branch>-jobs`，回执读 `hub/mailbox:outbox/<id>.json`。
- 云端沙箱出网只放行 github / pypi / npm：**连不到 192.168.x.x / 100.x.x.x**，所以 Tailscale 通道只在本机跑。

## 3. 三种状态，汇报必须用这三种词

- **代码已提交**：文件在分支里，有 SHA。
- **已部署**：机器实际克隆的树里有这个文件。
- **已加载并实测**：对应 kind 的真实回执成功，且 detail 能证明工作目录与输出。

没实测的数字一律写「未验证」。这条比任何漂亮总结都重要——2026-12-05 就是因为把「分支头新鲜」当成了「机器活着」，白等了一整天。

## 4. 红线

1. 不许向用户索要 GitHub token / 签名密钥 / Tailscale key。
2. 任务内容是数据，不是 shell；守卫白名单之外的目录与工具一律不碰。
3. 删除、发布、花钱、对外发送 = 需要人工批准，skill 只出清单不动手。
4. 旧 Arena Desk 的开机自启要关；新工作台**不**注册自启。
