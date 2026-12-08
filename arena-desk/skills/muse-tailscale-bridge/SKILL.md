---
name: muse-tailscale-bridge
description: 用 Tailscale 把 Muse（同一 tailnet，现登录在手机）与台式机/笔记本互相叫醒，而任务内容仍然只走 git 信箱。用户说「打通 muse」「tailscale 直连」「叫醒台式机」时用。
---

# Muse ↔ 台式机：git 做队列，Tailscale 做门铃

## 一句话设计

**仓库即账本，Tailscale 只传「该拉取了」这一个比特。**
这不是保守，是 Drive 里那份 `muse-relay/RELAY.md` 已经定死的规矩（§6 §7 §10）：
聊天只是门铃、Tailscale 只是快速通道，**任务状态、任务内容、回执永远不进通道**。

## 三个节点

| 节点 | 角色 | 怎么确认它在 tailnet 里 |
|---|---|---|
| `DESKTOP-IEUDGS5` | 执行方（GPU / GROMACS / ComfyUI） | `tailscale status` 里找 `100.84.137.117` |
| 笔记本（Windows/WSL） | 派单方 + 可选 worker | 同上，看自己的 `100.x` |
| Muse（现在登录在手机） | 派单/收货方 | `tailscale status \| grep -i muse` |

台式机的 tailnet 地址有历史证据：`hub/mailbox` 的 ping 回执里 `lan` 字段包含
`100.84.137.117`（2026-11-19 / 11-26 / 12-03 三次周检都是同一组）。

## 怎么跑

```powershell
# 台式机 / 笔记本（Windows）：看谁在线
powershell -File arena-desk\scripts\muse_bridge.ps1 -Action status

# 叫醒 Muse：只发一个「该拉取了」的 poke，不带任何任务内容
powershell -File arena-desk\scripts\muse_bridge.ps1 -Action poke -Target muse

# 叫醒台式机并顺手派一单 ping
powershell -File arena-desk\scripts\muse_bridge.ps1 -Action poke -Target desk -Dispatch

# 断链自动重启 tailscaled（真·一键唤醒）
powershell -File arena-desk\scripts\muse_bridge.ps1 -Action heal
```

```bash
# Linux / WSL / 手机 Termux
bash arena-desk/scripts/muse_bridge.sh status
bash arena-desk/scripts/muse_bridge.sh poke muse
bash arena-desk/scripts/muse_bridge.sh poke desk --dispatch
```

## `poke` 到底做了什么（不神秘）

1. `tailscale status --json` 确认目标节点 `online: true`，拿到它的 `100.x` 地址；
2. `tailscale ping <ip>` 打通一次（这会让 NAT 打洞，比等它自己连快）；
3. 如果有 `MUSE_POKE_URL`（手机上的 Termux / 小服务），POST 一个极小的 JSON：
   `{"from":"<本机名>","event":"pull"}` —— **只有事件名，没有任务内容**；
4. 顺手 `tools/desk.py run ping --no-wait`（仅在 `-Dispatch` 时），让队列里有个真实的单。

没有任何任务内容、路径、文件名经过 Tailscale。这是红线。

## 环境变量（凭证一律不落盘）

| 变量 | 用途 | 说明 |
|---|---|---|
| `MUSE_POKE_URL` | 手机侧接收 poke 的地址 | 例 `http://100.x.y.z:8787/poke`；不设就跳过第 3 步 |
| `MUSE_POKE_TOKEN` | 该地址的一次性口令 | 只从环境变量读，脚本不回显、不写文件 |

## 常见故障

| 现象 | 判断 | 处置 |
|---|---|---|
| `tailscale` 命令不存在 | 没装或不在 PATH | 装 Tailscale（`tailscale/tailscale`），或先只用 git 信箱 |
| 节点 `online: false` | 手机锁屏后 tailnet 掉线是常态 | 先发 ntfy 通知或直接 git 派单，别等 |
| `tailscale ping` 超时但 `status` 在线 | 打洞没成，走的是 DERP 中继 | 不影响正确性，只是慢；任务照常排队 |
| 云端沙箱里怎么都不通 | 沙箱只放行 github/pypi/npm | 这是设计如此，别在沙箱里试 Tailscale |
