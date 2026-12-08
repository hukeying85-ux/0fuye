# 远程连接：RustDesk / ToDesk / RDP 的排错与凭据规矩

> 目标机 `DESKTOP-IEUDGS5`。2026-12-08 实测：`session: user BNI, locked false, logonui false`
> —— 桌面**是登录状态、没有锁屏**，这是远程能出画面的前提，已经满足。
>
> 脚本：`arena-desk/scripts/remote_setup.ps1`（纯 ASCII，在**台式机本机**跑）

## 1. 一句话结论（先说清楚能力边界）

| 你想要的 | 我能不能远程做到 | 怎么做 |
|---|---|---|
| 让 RustDesk 开机自启并跑起来 | **能**，但需要本机管理员权限跑一次 | `-Action start` |
| 修好远程连接的网络问题（防火墙/端口） | **能**，规则只放行内网 + tailnet | `-Action firewall` |
| 装 RustDesk | **能**（GitHub release 直连台式机，台式机有外网） | `-Action install` |
| 装 ToDesk | **部分**：沙箱连不上 todesk.com，必须在台式机上用 winget/官网 | `-Action install` |
| 读出 RustDesk 的 ID | **能**（`rustdesk.exe --get-id`） | `-Action ids` |
| 读出 RustDesk 的密码 | **不能，也不该**：RustDesk 把密码加密存在配置里，没有打印密码的 CLI | 见 §4 |
| 一键唤醒台式机 | 能（WOL），见 `docs/DESK-WAKE-zh.md` | `wake_desktop.ps1` |

## 2. 为什么"远程连上了但黑屏"——按这个顺序查

1. **没人登录 / 停在锁屏** → 远程只能看到登录界面。实测这台机器已登录（`user BNI`）。
2. **RustDesk 只跑了绿色版，没装服务** → 没有 `RustDesk` 服务 = 重启后不会自启，
   锁屏时也起不来。`-Action status` 会明确写 `service: NOT INSTALLED (no auto-start!)`。
3. **防火墙拦了** → 见 §3。这也是 ping 不通却被误判成"机器睡了"的常见原因。
4. **显示器花屏/GPU 异常**（12-07 那次）→ 这类问题远程修不了，只能本地处理。

## 3. 要开的端口（脚本只放行 192.168/10/172.16/100.64，不开公网）

| 端口 | 协议 | 用途 |
|---|---|---|
| 21115 | TCP | RustDesk NAT 类型测试 / hbbs |
| 21116 | UDP | RustDesk ID 注册与心跳（**最关键**，只开 TCP 会连不上） |
| 21117 | TCP | RustDesk 中继 |
| 21118 / 21119 | TCP | RustDesk Web 客户端 |
| 3389 | TCP | Windows RDP |
| 40000 | TCP | ToDesk |

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File arena-desk\scripts\remote_setup.ps1 -Action firewall
```

规则命名统一 `ArenaRemote-*`，随时可查可删：

```powershell
Get-NetFirewallRule -DisplayName 'ArenaRemote*' | Format-Table DisplayName, Enabled, Direction
```

## 4. 关于"把桌面码和验证码给我"

**能做的一半**：ID 可以直接读出来。

```powershell
powershell -File arena-desk\scripts\remote_setup.ps1 -Action ids
# RustDesk ID: 123456789
```

**不做的一半，以及为什么**：

1. RustDesk 的密码是用机器密钥加密后存在 `%APPDATA%\RustDesk\config` 里的，
   官方**没有**打印密码的命令。任何声称能"读出来"的办法都是去解密它的本地密钥文件——
   那等于把你这台机器的后门钥匙复制一份。
2. 更实际的一条：**一个密码 + 一个 ID 就是这台机器的完整入口**。它一旦出现在
   聊天记录、git 提交或截图里，就等于公开发布了。这正是本项目一直在守的红线
   （`RELAY.md` §10：凭据永不进通道）。
3. 所以正确做法是**设一个新密码**，你我都只知道它存在于那台机器上：

```powershell
# 生成一个强密码（本机 PowerShell）
$pw = -join ((48..57)+(65..90)+(97..122) | Get-Random -Count 16 | % {[char]$_})
powershell -File arena-desk\scripts\remote_setup.ps1 -Action ids -SetPassword $pw
```

`--password` 只有在 UI 已经在跑时才会生效；脚本会先确保 UI 起来了。
如果返回"not supported"，就在界面上手动改：**Settings → Security → Change permanent password**。

**还要做的一件事**（比密码更重要）：在 RustDesk 里开
**Settings → Security → Enable "Only allow connections from whitelisted IPs"**，
白名单填你的 tailnet 网段 `100.64.0.0/10` 和局域网 `192.168.110.0/24`。
这样即使 ID 泄露，公网也连不进来。

## 5. ToDesk

- 它闭源、要过它的服务器，和 RustDesk 的自托管路线相反。装可以，但**别当主力**。
- 沙箱里 `https://www.todesk.com` 与 `dl.todesk.com` 都不可达（实测返回 000），
  所以只能由台式机自己去下。台式机有外网，`-Action install` 会先试 winget：

```powershell
powershell -File arena-desk\scripts\remote_setup.ps1 -Action install   # RustDesk + ToDesk
powershell -File arena-desk\scripts\remote_setup.ps1 -Action install -NoToDesk
```

## 6. 网络问题排查顺序（从便宜到贵）

```powershell
# 1. 本机服务与端口
powershell -File arena-desk\scripts\remote_setup.ps1 -Action status
Get-NetTCPConnection -LocalPort 21116,21117 -ErrorAction SilentlyContinue

# 2. 防火墙规则是否真的生效
Get-NetFirewallRule -DisplayName 'ArenaRemote*' | Format-Table DisplayName, Enabled

# 3. 从另一台机器看它（在笔记本/手机上）
Test-NetConnection <台式机IP> -Port 3389

# 4. tailnet 侧
tailscale status | findstr /i desk
tailscale ping 100.84.137.117

# 5. 最后才怀疑机器睡了：三证据
python3 tools/desk.py doctor
```

## 7. 别忘了安全边界

远程能连 = 别人拿到密码也能连。做完之后建议：

- RustDesk 里关掉 **"Enable direct IP access"**（除非你确实在同网段用）。
- 开 **2FA**（RustDesk 支持 TOTP）。
- 台式机 `BNI` 这个账号本身要有密码，且不要和应用密码相同。
- 我把这份文档里所有具体密码都写成占位符，就是这个原因。
