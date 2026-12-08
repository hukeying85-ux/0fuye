# Arena 工作台

一个本地网页工作台，把「这轮对话做了什么」摊开：会话台账、提示词、台式机/Muse 通道、
Drive 归档方案、尺寸规矩、空间回收、skills 库。

**每条数据都有出处**：会话与回执读自 git（`arena/*-jobs:inbox/` + `hub/mailbox:outbox/`），
Drive 清单读自连接器当次返回。工作台不编数字，没有的字段显示「—」。

```bash
python3 arena-desk/workbench.py --open          # 只读，默认 127.0.0.1:17865
python3 arena-desk/workbench.py --allow-dispatch # 允许在网页上真的派单
python3 arena-desk/workbench.py --host 0.0.0.0   # 让同 Wi-Fi 的手机/预览能打开
```

stdlib only：没有 npm、没有 CDN、没有构建步骤。Pillow 只在出图时需要。

## 目录

```
arena-desk/
  workbench.py                 单文件工作台（http.server + 一个 HTML 字符串）
  data/
    conversations.json         台账：14 会话 / 39 工单 / 709 回执（build_ledger.py 生成）
    prompt-ledger.json         提示词台账 10 条（原话→解读→状态→证据→复刻）
    disk-facts.json            台式机盘余量 + 清理工具选型（实跑回执）
    disk-reclaim.json          分级后的可回收清单
    drive-root-20261208.json   Drive 根目录 37 项的快照（连接器实取）
    drive-plan.json            按月份归档方案（plan_drive.py 生成）
    repos.json                 推荐的开源仓库 + 星数（2026-12-08 实测）
  scripts/
    build_ledger.py            从 git 信箱重建台账（--check 可做 CI）
    plan_drive.py              Drive 快照 → 月份归档方案
    imagespec.py               壁纸/表情包尺寸规矩的可执行版本 + 总预览图
    wake_desktop.ps1           一键唤醒台式机（WOL + 心跳证据）+ 关旧自启
    muse_bridge.ps1 / .sh      Muse ↔ 台式机 Tailscale 门铃
    disk_audit.ps1             大文件盘点；-Apply 只删缓存白名单
    remote_setup.ps1           RustDesk 起服务/防火墙/取 ID/装 ToDesk
  skills/                      9 份 SKILL.md（新对话复制即用）
  docs/                        尺寸规矩 / 空间回收 / 唤醒 / Muse / 远程连接 五份说明
  media/demo/                  尺寸规矩的实跑样例（素材 + 成品 + 预览图）
```

## 工作台九个 tab

| tab | 内容 | 数据来源 |
|---|---|---|
| 总览 | 会话数、工单数、回执数、kind 分布、三条命令 | `conversations.json` |
| 对话台账 | 按天 × 类型；每个会话的每单状态与回执摘要 | git 信箱 |
| 提示词 | 10 条：原话 / 解读 / 状态 / 证据 / 复刻命令 | `prompt-ledger.json` |
| 台式机 · Muse | 存活、心跳、worker 报告、支持的 kind；派单；Tailscale 与唤醒命令 | `desk.py doctor`（实时） |
| 硬盘整理 | 37 项 → 15 个文件夹，含必须先处理的明文凭据 | `drive-plan.json` |
| 尺寸规矩 | 四类产物尺寸表 + 总预览图 + 一条命令复刻 | `imagespec.py` |
| 台式机空间 | 分级清单（安全删 / 先归档 / 别碰） | `desk.py run files` 回执 |
| Skills | 9 份 skill 全文 + 推荐仓库（13 条，星数实测） | `skills/*/SKILL.md` |

## 已验证的部分（2026-12-08）

- `desk.py doctor`：`alive: true`，16 种 kind，心跳 12.3 min，worker 报告 0.5 min。
- `files survey`（工单 `20260828/…a3aa`）：C: 236.7/475.7 GB、F: 1260.6/3726.0 GB 空闲；
  `CGMD-Hub-Poll` 与 `CGMD-Hub-Poll-F` **同一秒触发**（多 worker，需要停一个）。
- `selfcheck`（工单 `…6db0`）：14 pass / 4 warn / 0 fail，WSL home 855.5 GB 空闲。
- 派单实测：`20261208T080228-adce`（ping）由 `DESKTOP-IEUDGS5` 在 16:16:54 回执 `ok`，
  0.58 s，`gmx 2025.1`、`RTX A4000 16 GB`，`lan` 里含 tailnet `100.84.137.117`。
- `imagespec.py demo`：6 张不同比例素材 → 全部精确 3840×2160，`verify` ok，预览图生成。
- `wake_desktop.ps1 -Action status` 依赖的 doctor / ARP / WOL 逻辑在沙箱内无法执行 Windows 分支，只做了纯 ASCII 与配平检查。
- `workbench.py`：8 个 tab 的 API 全部 200，预览图可访问。

## 远程连接（2026-12-08 新增）

```powershell
powershell -File arena-desk\scripts\remote_setup.ps1 -Action status
powershell -File arena-desk\scripts\remote_setup.ps1 -Action fix                 # 服务自启 + 防火墙
powershell -File arena-desk\scripts\remote_setup.ps1 -Action ids -PromptPassword
powershell -File arena-desk\scripts\remote_setup.ps1 -Action install             # RustDesk + ToDesk
```

- 桌面码（ID）走 RustDesk 自带 `--get-id`，可读。
- **验证码（密码）不代读、不转述**：RustDesk 没有打印密码的 CLI，只能解密本地密钥；
  而"一个 ID + 一个密码"就是整台机器的入口。脚本改为由你设新密码，并配 IP 白名单 + 2FA。
- 防火墙放行只限 `192.168/10/172.16/100.64`（含 tailnet），**不开公网**。
- 实测：台式机 `locked false, logonui false` —— 远程看的黑屏不是锁屏造成的。

## 没有验证的部分（不许当成已完成）

- `wake_desktop.ps1`、`muse_bridge.ps1`、`disk_audit.ps1`、`remote_setup.ps1`：**沙箱里没有
  Windows 机器可跑**，只做了纯 ASCII 与花括号配平检查。第一次请先用 `-Action status` / 不带 `-Apply`。
- 台式机空间盘点：需要台式机在线时执行 `files survey`，本文档里的体积是历史记录的估计。
- Drive 归档：按你的要求**只出方案，没有搬动任何文件**。

## 红线

1. 不向用户索要任何 token / 密钥。
2. 删除、发布、花钱、对外发送 → 人工批准；工作台默认只读。
3. 旧 Arena Desk 的开机自启要关；**新工作台不注册自启**。
4. 任务内容永远走 git，不进聊天、不进 Tailscale。
