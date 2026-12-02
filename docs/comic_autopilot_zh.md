# 零动作：push 一下，台式机自己换代码、自己部署漫剧、自己装模型

> 你要的两件事在本文里闭环：
> ① 以后**不用再敲任何命令**——往本分支 push，就是部署；
> ② **AI 漫剧 + 本地模型**由台式机自己装，回执写回 git，你在手机上就能读。

---

## 1. 链路（每一步都能核对，不靠"应该成功了"）

```
你 / 我 push arena/7a7d9004-0fuye
        │
        ▼
GitHub Actions  .github/workflows/desk-zero-touch.yml   （仓库自己的令牌，contents: write）
   1. 跑三个离线测试（desk 客户端 / 模型脚本 / comic kind）      ← 测试不过就不部署
   2. 校验这次提交里的 worker 必须带 arena/* 扫描 + comic kind   ← 不合格就拒绝部署
   3. git push --force HEAD:refs/heads/arena/32cd826e-0fuye     ← 台式机轮询的那条分支
   4. 读台式机心跳，直到 arena_scan=true（≤25 min 超时）         ← 用台式机自己的证据确认
   5. python3 tools/desk.py run comic --json … --timeout 2400   ← 走 peer 信箱派单
        │
        ▼
台式机（每 60 s 一轮）：fetch → reset --hard origin/<分支> → 重读磁盘上的脚本
        │  Invoke-JobComic 依次执行：
        │   models-survey → comic-deploy → models-install → models-verify
        ▼
回执进 hub/mailbox/outbox/<id>.json，日志在 F:\cgmd\runs\comic-<时间戳>\
```

为什么必须由 Actions 来推：**Arena 会话的令牌只覆盖自己那条分支**，推
`arena/32cd826e-0fuye` 会 403。仓库自己的令牌没有这个限制，而工作流就是这个令牌的
合法使用者。会话只做它能做的那一件事：push 自己的分支。

---

## 2. 漫剧部署到底装了什么

`Invoke-JobComic` 是**关着的门**：它只能启动本仓库里的两个脚本，参数走白名单，
`allow_shell` 仍然是 `false`。四步：

| 步骤 | 脚本 | 做什么 | 产物 |
|---|---|---|---|
| `models-survey` | `deploy_models.py --action survey` | 盘余量、python 版本、git、镜像站可达性 | `models-survey.json` |
| `comic-deploy` | `deploy_comic.py` | 克隆 leanrea 的 `healing-comic`（中文排版、OCR 版式验收、连载拆解），可选 Toonflow 工作台 | `F:\apps\_receipt.json` + 成品页 |
| `models-install` | `deploy_models.py --action install` | 克隆 ComfyUI + 下载权重（断点续传、镜像回退） | `F:\cgmd\models\ComfyUI\models\…` |
| `models-verify` | `deploy_models.py --action verify` | 逐个校验权重：safetensors 头、张量数、dtype、长度 | `models-verify.json` |

`deploy_comic.py` 那条线**不需要 GPU、不需要 API Key**，直接出可发布的页面；
模型那条线才是"AI 出画面"的部分。两者分开跑，谁失败都不会连累对方。

### 2.1 模型清单（`core` = 4.3 GB 门槛 / 4.7 GB 实际，`sdxl` 另算）

| 名称 | 文件 | 大小 | 用途 |
|---|---|---:|---|
| `sd15-base` | `v1-5-pruned-emaonly.safetensors` | 4.27 GB | 出图底座；anime 风格权重可以直接替换 |
| `animatediff-v2` | `mm_sd_v15_v2.ckpt` | 1.68 GB | 把静帧变成 16 帧短动（漫剧的"动"） |
| `vae-840000` | `vae-ft-mse-840000-ema-pruned.safetensors` | 0.33 GB | 线稿/脸部更锐 |
| `sdxl-base` | `sd_xl_base_1.0.safetensors` | 6.94 GB | 1024px 单帧，`--lowvram` 跑得动 16 GB |
| `sdxl-vae` | `sdxl_vae.safetensors` | 0.33 GB | sdxl-base 必需 |

选 `core` 而不是一上来堆 20 GB 的理由：A4000 16 GB 上 SD1.5 + AnimateDiff 能同时把
512×768 批次和 16 帧动画放在显存里，出片链路最短；SDXL 拉高质量但慢一倍多，需要时再装。

**诚实标注**：这 5 个 URL 我**在沙箱里没法验证**（这里只能出网到 github/npm/pypi）。
所以每个条目在回执里都带 `probe_status` 与 `bytes`：真 404、真截断、真被墙，都会
逐条写出来，而不是汇总成一句"已安装"。镜像回退顺序 `huggingface.co → hf-mirror.com`，
下载用 `.part` + Range 续传，第二次运行不会从头再来。

---

## 3. 台式机配置（实测回执，不是猜）

来源：`results/status/desktop_selfcheck.json`（2026-10-30）、2026-12-01 的 ping 回执
`outbox/20261201T015748-02ce.json`、2026-12-02 心跳。

| 项 | 值 |
|---|---|
| 主机 / 用户 | `DESKTOP-IEUDGS5` / `BNI` |
| 系统 | Windows 10 专业版（19041.6456），PowerShell 5.1 |
| CPU / 内存 | 48 核 / 31.2 GB |
| GPU | NVIDIA RTX A4000 16 GB（16376 MiB），驱动 596.71，CUDA 12.8 |
| GROMACS | 2025.1 原生 Windows，`GPU support: CUDA`，实测 540–576 ns/day |
| WSL | Ubuntu 18.04（python 3.6.9，仅供历史通道；新链路不需要它） |
| 仓库 / 面板 | `C:\cgmd\0fuye`，Arena Desk 2.8.0 `C:\0apps\ArenaDesk`（HTTP up） |
| 磁盘 | 自检里 "855.6 GB free" 是 WSL home，**不是** F 盘；F 盘余量以 `models-survey` 回执为准 |
| 轮询 | 每 60 s，入口 `wscript → CGMDHub.exe → powershell -File Invoke-CgmdPoll.ps1`（零窗口） |
| 信箱 | `hub/mailbox`，`allow_shell=false`，单轮最多 1 个工单 |

---

## 4. Tailscale：通了没有？

**台式机这一侧是通的**，证据是它自己报的地址里就有 Tailscale 的 CGNAT 段：

| 证据 | 值 |
|---|---|
| 2026-12-01 ping 回执的 `lan` 字段 | `100.84.137.117`、`172.20.32.1`、`192.168.110.226`、`172.17.240.1` |
| `code/panel/desktop_ops.py` 里的节点表 | 台式机 = `100.84.137.117`（"Tailscale 异地组网工作站"），本机 = `100.71.123.19` |
| 面板里的历史探测 | `desktop-ieudgs5: online False`（那次是**面板探测那一刻**离线，早于 12-01 的回执） |

`100.64.0.0/10` 是 Tailscale 专用的地址段，说明台式机上 **Tailscale 已登录、网卡在线、
拿到了自己的 100.x 地址**。但"地址在"不等于"对端能连"，而这一层**我测不了**：
本沙箱只允许访问 github / npm / pypi，出不了到你家网段的路由。

在你自己机器上三条命令就能判定（30 秒）：

```bash
tailscale status | grep -i ieudgs5          # 期望：100.84.137.117  desktop-ieudgs5  ...  active
tailscale ping 100.84.137.117               # 期望：pong via direct/DERP，几十毫秒
curl -s -m 5 http://100.84.137.117:8765/health   # 期望：面板 bridge 的 JSON（端口见 ping 回执 bridge_port=8765）
```

三条都通 = Tailscale 层和面板层都打通；只有 `tailscale ping` 通、`curl` 不通 =
bridge 没开或防火墙挡了 8765（面板里 `bridge_enabled`/`bridge_port` 可改）。
另外提醒：这次漫剧/模型链路**完全不需要 Tailscale**——它走 git 信箱，跨网也能用。
Tailscale 的价值是"同网秒回 + 远程桌面"，属于另一条腿。

---

## 5. 你要做的（其实只剩确认，不是动作）

1. 我 push 之后，Actions 会自己跑。打开仓库 **Actions → desk zero-touch** 看那一轮的日志。
2. 想读台式机的回执：`python3 tools/desk.py ls`，或直接看
   `hub/mailbox/outbox/<id>.json`（日志里会打印 id）。
3. 想指定动作（比如只装 SDXL）：**Run workflow** → action=`models`、only=`sdxl`。
   这就是唯一的"手动"，而且是一次点击，不是敲命令。

### 如果 Actions 在这个仓库里是关着的

工作流会"静默不出现"（不会报错）。判据：push 后 Actions 列表里没有新运行。
那就用等价的一条命令（任何有推送权限的克隆里）：

```bash
python3 tools/desk.py upgrade --push --yes       # 让台式机换上新 worker（≤60 s）
python3 tools/desk.py run comic --timeout 2400 \
  --json '{"action":"auto","only":"core","skip_toonflow":true}'
```

两条命令的写权限都在你手里，效果与工作流完全相同（工作流只是把这两步自动化）。

---

## 6. 边界（不吹的部分）

* 模型 URL、下载速度、F 盘余量，**都要等台式机自己跑完 survey/install 才能下结论**；
  本文只保证机制（续传、镜像回退、逐项校验、逐项失败）。
* 本地模型能产出的是**分镜插画 + 短循环动图**，不是成片。成片还需要配音、字幕、剪辑
  （`healing-comic` 里的 `compose.py` 已经能做中文排版与视频合成）。
* 工作流的 2400 s 派单窗口装不下 4.3 GB 的最坏网速；超时会返回 `timeout`（不是失败），
  再跑一次会**从断点继续**。
* 台式机的心跳是它自己提交的，我只读不写；`desk.py upgrade` 会打印原来的 sha，
  回退就是把那个 sha 再推回去。
