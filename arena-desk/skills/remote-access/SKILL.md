---
name: remote-access
description: 修台式机的远程连接（RustDesk / ToDesk / RDP）：服务自启、防火墙只放行内网与 tailnet、读出 RustDesk ID、安全地设置新密码而不是索取旧密码。用户说「rustdesk 起不来」「远程连不上」「桌面码验证码」时用。
---

# 远程连接：RustDesk / ToDesk / RDP

脚本：`arena-desk/scripts/remote_setup.ps1`（纯 ASCII，**在台式机本机**跑）
说明：`arena-desk/docs/REMOTE-ACCESS-zh.md`

## 一分钟版本

```powershell
# 看现状（只读）
powershell -File arena-desk\scripts\remote_setup.ps1 -Action status

# 起服务 + 开自启 + 开 RDP + 放行端口（防火墙规则只对 192.168/10/172.16/100.64）
powershell -File arena-desk\scripts\remote_setup.ps1 -Action fix

# 读 ID，并**设一个新密码**（不是去读旧密码）
powershell -File arena-desk\scripts\remote_setup.ps1 -Action ids -PromptPassword

# 装 RustDesk（GitHub release 1.5.4）+ ToDesk（winget）
powershell -File arena-desk\scripts\remote_setup.ps1 -Action install
```

## 硬规则（这几条比脚本本身重要）

1. **不索取、不打印密码。** RustDesk 的密码是加密存储且没有打印它的 CLI；
   任何"读出来"的办法都是去解密本地密钥文件 = 复制这台机器的入口。
2. **要凭据就设新的。** `-PromptPassword` 用隐藏输入设一次（`-SetPassword` 会留在
   PowerShell 历史里，只在非交互场景用），密码只存在于那台机器上。
   一个 ID + 一个密码 = 完整入口，它不该出现在聊天、git 或截图里。
3. **端口只对内网 + tailnet 开。** 脚本生成的 `ArenaRemote-*` 规则 `RemoteAddress`
   限定为 `192.168.0.0/16, 10.0.0.0/8, 172.16.0.0/12, 100.64.0.0/10`，不开公网。
4. **比密码更有效的是白名单**：RustDesk → Settings → Security →
   "Only allow connections from whitelisted IPs"，填 `100.64.0.0/10` 与家里网段。
5. **ToDesk 是闭源且过它的服务器**，可以装，但不建议当主力；RustDesk 可自建
   （`rustdesk/rustdesk-server`，hbbs/hbbr）。

## 「连上了但黑屏」的排查顺序

1. 没人登录 / 停在锁屏 → 只能看到登录界面。今天实测：`user BNI, locked false, logonui false`。
2. 只跑了绿色版没装服务 → `-Action status` 会写 `service: NOT INSTALLED (no auto-start!)`。
3. 防火墙拦了 → `-Action firewall`；UDP 21116 必须开，只开 TCP 会连不上。
4. 显示器/GPU 故障（12-07）→ 远程修不了。

## 已知的环境事实

- 沙箱连不上 `todesk.com` / `dl.todesk.com`（实测 HTTP 000），所以 ToDesk 的下载
  必须由台式机自己完成；台式机有外网。
- `rustdesk.exe --get-id` 能读 ID（1.5.4 保持这个用法）；`--password` 只在 UI
  已运行时有效，脚本会先把 UI 拉起来。
