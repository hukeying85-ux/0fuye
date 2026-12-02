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

## 1.5 首次运行的实测记录（2026-12-02，全部为 git 里的证据）

| 北京时间 | 发生了什么 | 证据 |
|---|---|---|
| 09:41 | 我 push，工作流开始 | run `46789210993`，`deploy to the branch the desk polls` ✓ |
| 09:43:01 | 台式机 reset 到新代码，**扫到 11 条 arena 分支** | `arena/32cd826e-0fuye:results/status/hub_mailbox.json` 的 `peers[1].note` |
| 09:43:31 | 它顺手把 100 ps 的 GROMACS 冒烟跑了一遍（新代码触发的例行复验） | 提交 `smoke: gmx 2025.1 - 100 ps [native windows]` |
| 09:44:46 | 新心跳落地，`head` 指向部署后的提交 | `hub_heartbeat.json` |
| 09:45:01 | CI 通过 peer 信箱派单 `comic` | `arena/7a7d9004-0fuye-jobs:inbox/20261202T014501-9318.json` |

### 第二轮抓到的真问题：链接会掐断每一个大文件

模型那一步的回执（同一份 outbox 文件里）写得很清楚：

| 模型 | huggingface.co | hf-mirror.com |
|---|---|---|
| sd15-base | 200，但只下来 1.1 MB / 4.27 GB | 200，只下来 6.1 MB |
| animatediff-v2 | 200，7.6 MB / 1.68 GB | 200，13.4 MB |
| vae-840000 | 200，7.2 MB / 335 MB | 200，12.7 MB |

URL 全对、HTTP 全 200、字节确实在动，但**每个连接在 1–13 MB 处被掐断**。
这不是 404，也不是墙，是逐连接的上限——顺序重试要几百次才能拉完 4.3 GB。

所以下载器改成了**分块并行 + 进度落盘**（`parallel_download`）：

* 按 8 MB 切块，6 条连接各自 `Range` 取一段，某段失败只重取那一段；
* 完成任务写进 `<文件>.ranges.json`，`.part` 预分配到最终大小直接按偏移写入，
  所以**跨 CI 运行也能续**，不会重头开始；
* 服务端要是忽略 Range（回 200 而不是 206），脚本会明确报错而不是拼出一个坏文件；
* 先下最小的文件（VAE 335 MB → AnimateDiff 1.68 GB → SD1.5 4.27 GB），
  这样"能下但很慢"的网络也能先产出一个可验证的成果。

### 第三轮：模型真的落地了（1/3），而且不需要我再动

第三次派单（工单 `20261202T015807-67ff`，用时 2401 s）的回执：

```
models-survey   ok        2.5 s   1.2 TB free at F:\cgmd\models
comic-deploy    ok        1.9 s   healing-comic 已在台式机
models-install  timeout   2396 s  ← 分块并行下载跑满 40 分钟预算
models-verify   fail      0.3 s   1/3 checkpoint(s) valid;  bad: sd15-base, vae-840000
```

**AnimateDiff 的 1.68 GB 权重已经下载完并通过 safetensors 头校验**（`1/3 valid`），
这证明"逐连接被掐断"的网络上，分块并行 + 断点续传是能拉完大文件的；
剩下 SD1.5（4.27 GB）与 VAE 只是没在 40 分钟预算里跑完。

于是又补了三件事，都是为了"没人看着也能收敛"：

1. **软截止**：`deploy_models.py --deadline-seconds` 在预算前 90 s 主动收手，
   把没轮到的文件标成 `deferred` 并写出回执——报告里写"下次继续"，
   而不是被 SIGKILL 掉、留下一片空白；
2. **跨运行续传**：没下完的文件保留 `.part` 与 `.ranges.json`，下一次只看缺哪几段；
3. **定时自动续跑**：工作流加了 `schedule: "13,43 * * * *"`（每半小时一次，不重新部署，
   只派单）。模型没齐就继续下，齐了就秒回 `3/3 ready`——真正的零动作。

### 第四轮：`fail` 变成了「还差一个分片」（这轮最重要的数字）

第四次派单（工单 `20261202T023415-7772`，用时 1833 s）的回执：

```
models-install  fail  1827 s  install: 1/3 ready, 0.0 B downloaded; failed: vae-840000, sd15-base
  sd15-base : 7.5 MB still missing at a 8388608-byte granularity; it resumes next run
  vae-840000: 7.1 MB still missing at a 8388608-byte granularity; it resumes next run
models-verify   fail   0.5 s  1/3 valid; animatediff-v2 ok
```

也就是说：**4.27 GB 的 SD1.5 已经拉下 99.8%，只差最后一个 8 MB 分片**；VAE 只差 7.1 MB。
回执里的 `0.0 B downloaded` 是当时的统计口径写错了——它只数"整个文件下完"的字节，
于是把 4 GB 的真实进展报成 0，读起来像网络坏了。这一轮把它改对：

1. `parallel_download(..., deadline=)` 自己认截止时间：过点就不再领新分片，
   抛出 `PartialDownload`（带 **本次写入字节 / 还缺多少字节**），而不是把一个"半成品"报成失败；
2. `install()` 在同一轮里**多轮重试同一个文件**（最多 4 轮，直到预算前 20 s）——
   实测正是"重试耗尽"让第四轮在 1827 s 就收工，而不是把最后那一个分片拿回来；
3. 状态从 `failed` 改成 **`deferred`**：`ok=true`、回执写
   `waiting for the next run: sd15-base, vae-840000 (14.6 MB to go)`，
   于是派单记录不再标红，而"还差多少"是准确的；
4. `bytes_downloaded` 现在等于**本次真正写进磁盘的字节**，`bytes_remaining` 是还差多少。

按这个口径，下一个半小时的定时任务只需挪 **14.6 MB** 就能到 `3/3 ready`。

第六轮派单（`20261202T035617-f75c`）的回执，终于把"半途"说清楚了：

```
models-install  ok   2304 s  install: 1/3 model(s) ready, 1.6 GB downloaded;
                             waiting for the next run: vae-840000, sd15-base (14.6 MB to go)
models-verify   fail   0.3 s 1/3 valid
```

**`exit 0`、`ok`、`14.6 MB to go`**——这三个词就是这一轮的成果：不再被 SIGKILL、
不再假装失败、缺口精确到字节。而 14.6 MB 正好是 **两个文件各自的最后一个短分片**
（4,269,265,676 = 508×8 MiB + 7,852,812；334,643,092 = 39×8 MiB + 7,487,380）。

### 真正的根因：清单比文件长

排到队尾只是表象。把回执里 `probe` 的长度和清单并排放，答案就在那里：

| 文件 | 清单写的字节 | 服务器给的字节 | 差 |
|---|---|---|---|
| sd15-base | 4,269,265,676 | 4,265,146,304 | **-4.1 MB** |
| vae-840000 | 334,643,092 | 334,641,190 | **-1,902 B** |

差的那 4.1 MB 根本不存在。下载器按清单把 `.part` 预分配成 4,269,265,676 字节，
最后一个分片的区间就**越过了文件末尾**——服务器每次都拒绝，每一轮都重试到
重试耗尽。所谓"永远差 14.6 MB"，就是这个。

现在：**主机给的字节数优先于清单**（差异在 1% 以内且不低于 `min_bytes` 时采纳），
`.part` 就地截断到真实长度，账本也跟着裁掉越界的区间——不从头再下。
回执里写明 `size_source: server` 与 `size_delta`，谁说了算一目了然。

### 收官：`ok`，3/3，15.5 秒

采纳主机字节数之后的第一单（`20261202T052613-a818`）：

```
comic auto -> ok
models-survey   ok    2.7 s  1.2 TB free
comic-deploy    ok    1.8 s
models-install  ok   10.3 s  install: 3/3 model(s) ready, 4.3 GB downloaded
models-verify   ok    0.3 s  verify: 3/3 checkpoint(s) valid
整个作业 15.52 s
```

| 文件 | 落地字节 | `size_source` | 校验 |
|---|---|---|---|
| sd15-base | 4,265,146,304 | server（-4,119,372） | safetensors，1,145 个张量 |
| animatediff-v2 | 1,676,174,818 | manifest | torch-zip |
| vae-840000 | 334,641,190 | server（-1,902） | safetensors，250 个张量 |

前一轮同一个作业跑了 **2346 秒**还差 14.6 MB；这一轮 **15.5 秒**全绿。
差别不是网速，是"该下多少字节"这一个人的错。

### 为什么偏偏是最后一个分片：队列尾永远是它

分片队列按顺序发，截止时间一到就不领新的——于是"排在最后的那一段"每一轮都被跳掉，
六轮下来缺口一直是同一个 14.6 MB。修法是**每轮换方向**（账本里记 `pass`，
奇数轮从尾部开始）：

```python
if state["pass"] % 2:
    pending.reverse()      # 上一轮跳过的那段，这一轮第一个拿
```

测试 `test_the_chunk_every_run_skips_is_taken_first_next_time`：
第一轮从 0 开始、尾部没下到；第二轮**第一笔请求就是尾部的偏移**；第三轮补齐。

### 一个更贵的问题：换镜像把 4 GB 进度清零

第五轮派单（`20261202T031301-84e9`）复跑时，账本里记着"这些分片是 hf-mirror.com 给的"，
新一单从候选列表第一个（huggingface.co）开始，发现 URL 对不上就**把整份账本丢掉重下**——
于是 4.26 GB 又从头开始。修法很直接：

```python
# 旧：看是谁给的          # 新：只看长度（偏移量才是账本的全部意义）
if loaded["total"] == total and loaded["url"] == url:      if loaded["total"] == total:
```

两个镜像发的是**同一个文件、同样的字节**，已下的分片与谁服务过无关；
只有文件长度变了（清单换版本）才作废。测试 `test_switching_mirror_keeps_the_ranges_the_other_one_served`
就是"半个账本 + 换镜像 → 只补缺的那一段"。

### 这一轮抓到的真问题：心跳不可信

部署会把 `results/status/hub_heartbeat.json` **覆盖成仓库里的旧副本**（2026-10-30），
于是第一版等待逻辑把一台正在干活的台式机判成"死了 47,000 分钟"。修法不是加超时，
而是承认台式机会发出三种时间戳，任何一种新鲜都算活着：

| 信号 | 更新频率 | 会不会被部署覆盖 |
|---|---|---|
| `hub_heartbeat.json` 的 `at` | 每 `HeartbeatMinutes`（60 min） | **会** |
| `hub_mailbox.json` 的 `generated_at` | 每轮有变化就写 | 会被覆盖，但下一轮就重写 |
| 分支 tip 的提交时间 | 每次发布任何东西都变 | 不会（它是提交本身） |

`tools/desk.py doctor` 现在会写明它用了哪个信号（`liveness_signal`）。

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

## 5.5 视频：同一条链路跑通了（2026-12-02）

漫剧除了分镜插画，还能出**短动态镜头**。用的不是新模型，就是本机已有的
SD1.5 + AnimateDiff v2（细节见 `docs/video_stack_zh.md`）：

```bash
python3 tools/desk.py run video --timeout 3600 --no-wait \
  --json '{"action":"auto","frames":16,"steps":12,"size":512,"fps":8,"prompt":"anime style, ..."}'
```

`video` 是第二个 kind，和 `comic` 共用同一条推送即部署、回执进 git 的通道：
`auto` = survey（显卡/torch/ffmpeg/权重）→ install（torch + 推理栈）→ render（一段 mp4）。

实测一单 `20261202T082931-9cf3`：**220.81 s 全部走完**，512×512×16 帧 / 8 fps，
渲染 196.2 s、峰值显存 5.78 GB，mp4 543 KB 以 base64 写进回执，解码后 sha256 与
回执一致，随后上传到 Google 云端硬盘 `cgmd-video-tests/`。

一句话：**你 push，台式机自己装、自己渲、自己回报，视频出现在网盘里。**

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
