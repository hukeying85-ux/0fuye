# 打通 Muse：Tailscale 做门铃，git 做队列

> 事实基线（2026-12-08 实测）：
> - 台式机 `DESKTOP-IEUDGS5` 在 tailnet 里的地址 **100.84.137.117**
>   （来自 ping 回执 `20261208T080228-adce` 的 `lan` 字段，11-19 / 11-26 / 12-03 三次周检一致）；
> - Muse 现在登录在手机上，与台式机同一个 tailnet；
> - 我这轮从 `arena/e4e7e264-0fuye` 派出的 ping 由台式机在 16:16:54 回执，`status=ok`，
>   `gmx 2025.1`、`RTX A4000 16 GB`、耗时 0.58 s。

## 1. 三条通道，各干各的

| 通道 | 传什么 | 能不能传任务内容 |
|---|---|---|
| **git 信箱**（`arena/*` → `hub/mailbox`） | 工单 JSON + 回执 JSON | ✅ 只有它能 |
| **Tailscale**（`tailscale ping` / 派生 HTTP poke） | 一个事件词「该拉取了」 | ❌ 绝对不行 |
| 聊天（微信 / 手机 App） | `relay:task:<ULID>` 这种门铃 | ❌ 绝对不行 |

这条分工不是保守，是你 Drive 里 `muse-relay/RELAY.md` 定下的规矩（§6 §7 §10）：
**聊天只是门铃，Tailscale 只是快速通道，仓库即账本。**
理由很实在：任务进通道就会分叉，分叉了就没有唯一事实来源了。

## 2. Muse 两侧各自要什么

| 节点 | 需要的权限 | 不要做的事 |
|---|---|---|
| 台式机 | 对 `0fuye` 的读 + 往固定分支推心跳（已经具备） | 别为 Muse 单独再登一个 GitHub 账号 |
| 笔记本 | 对自己 `arena/<id>-jobs` 的写（Arena 会话天生就有） | 别去推 `hub/mailbox`（会 403，不是掉线） |
| Muse（手机） | 只要能收 poke + 能读 git（只读即可） | 别在手机上存签名密钥 |

## 3. 怎么跑

```powershell
# 谁在 tailnet 里
powershell -File arena-desk\scripts\muse_bridge.ps1 -Action status

# 叫醒 Muse（只发一个事件词）
powershell -File arena-desk\scripts\muse_bridge.ps1 -Action poke -Target muse

# 叫醒台式机，并顺手派一单 ping（留下真实回执当证据）
powershell -File arena-desk\scripts\muse_bridge.ps1 -Action poke -Target desk -Dispatch

# 本机 tailnet 掉线时重启服务
powershell -File arena-desk\scripts\muse_bridge.ps1 -Action heal
```

```bash
bash arena-desk/scripts/muse_bridge.sh status
bash arena-desk/scripts/muse_bridge.sh poke desk --dispatch
```

环境变量（只在环境里，脚本不回显、不写盘）：

```bash
export MUSE_HOST=muse                 # -Target muse 解析成它
export MUSE_POKE_URL=http://100.x.y.z:8787/poke
export MUSE_POKE_TOKEN=...            # 可选，一次性口令
```

## 4. 手机侧最小实现（如果你想要「手机被叫醒」）

手机上跑任何能接 HTTP 的服务都行，只要收到
`{"from":"...","to":"...","event":"pull"}` 后去拉 git 即可。
Termux 里最简单的形态：

```bash
# Termux
pkg install python git
python -m http.server 8787   # 换成你自己的小脚本，收到 /poke 就 git pull
```

不开这个也完全没问题：**没有 poke 时一切照常**，下一个 60 秒轮询周期照样会认领工单。
poke 只是省掉那最多 60 秒的等待。

## 5. 为什么云端沙箱里跑不了 Tailscale

Arena 沙箱出网只放行 `github.com / codeload / api.github.com / pypi / npm`，
连不到 `100.x.x.x` 和 `192.168.x.x`。所以：

- 沙箱里**只走 git 信箱**（`tools/desk.py`），别试 Tailscale；
- Tailscale 通道必须在台式机 / 笔记本本机跑；
- 这不是故障，是设计。把它当故障去排查会白白浪费很久。

## 6. 常见误判

| 现象 | 真正原因 |
|---|---|
| `tailscale status` 里 Muse `OFFLINE` | 手机锁屏后 tailnet 常掉线；等它解锁或直接用 git 派单 |
| `tailscale ping` 走 DERP 中继 | 打洞失败，只是慢，不影响正确性 |
| `desk.py` 403 | 会话 token 只覆盖自己那条分支，别推 `hub/mailbox` |
| 派单后 5 分钟没回执 | 分支刚建，worker 的分支列表有 5 分钟缓存（`peer_refresh_minutes`）；再等一轮 |
