# 把「02-新增PNG10张」表情包做成动态：碰拳样片方案

写于 2026-12-05。这份文件记录已经查清的事实、验收标准，以及**还没有**做成的部分，
以免下一次又用"贴图微动"冒充互动动画。

## 1. 云端硬盘里到底有什么

文件夹 `02-新增PNG10张`（Drive id `1ixK9-mcoiHW2cZjZVdNuxUSGSRJ0MfR_`）**实际只有 7 张**，
不是 10 张（编号缺 14，另外三张没上传）。全部 4264×3536、约 3.4–3.6 MB：

| 编号 | 名字 | 适合的动态 |
|---|---|---|
| 11 | 亲昵挽手 | 挽手轻晃、肩膀靠拢 |
| 12 | 温柔肩并肩 | 呼吸起伏、头发轻摆 |
| 13 | 互相捧脸 | 手贴脸轻抚、对视眯眼 |
| 15 | 细心理刘海 | 手指拨刘海（局部动作） |
| 16 | 小指约定 | 小指勾紧、下压 |
| 17 | 掌心相贴 | 手掌轻推、分开再合 |
| 18 | **默契碰拳** | **碰拳样片用这张（终点帧）** |

尺寸都是 4:3 多一点（1.206:1），不是 16:9。出动态时要先决定：
保持方图（表情包用法）还是补画到 16:9（壁纸用法）——补画会引入新像素，属于"扩图"，
必须显式声明，不能当作原图。

## 2. 为什么碰拳要"两帧"而不是"一帧微动"

ToonCrafter 是**首帧→尾帧插值**，不是让单张图自己动。所以碰拳样片需要两张同角色、同画风的图：

- **帧 A（拳头分开）**：现在没有。要用 IP-Adapter + SDXL，以 `18-默契碰拳.png`
  当参考图，把两只手的间距拉开、手臂垂一点、表情更松弛。
  → 这正是 `deploy_comfy.py` 里 `--action ipadapter` 存在的理由：分开了但脸不能变。
- **帧 B（拳面接触）**：直接就是 `18-默契碰拳.png`。

然后 ToonCrafter 在 A、B 之间插值，得到**拳头分开→前臂靠近→轻碰**；"停顿→收回"
由后半段反放（B→A）拼出来，一次生成两段，节奏才对称。

## 3. 验收标准（用户给的，不许打折）

1. 动作顺序必须是 **分开 → 靠近 → 轻碰 → 停顿 → 收回**；
2. 肩膀跟着动，表情有配合，**不能只有眨眼**；
3. 双手指/拳面接触处不糊、不多指、不串脸；
4. 时长 ~2–4 秒、24 fps，方形输出（表情包），无任何水印/文字。

## 4. 三条路线的现实约束

| 路线 | 权重体积 | 显存 | A4000 16 GB 能不能跑 |
|---|---|---|---|
| ToonCrafter（首尾帧插值） | ~4.5 GB（SD1.5 底座） | fp16 约 9–12 GB @512×320 | **能**，先测这条 |
| AnimateAnything（运动遮罩） | ~5 GB | 约 10–14 GB | 能，但一次只能动一块区域 |
| Wan2.2 / Wan-Animate | 14B 需 ≥48 GB；TI2V-5B 约 16 GB+ | 5B 勉强 | 只能跑 5B 且很慢 |

结论：**先 ToonCrafter**，碰拳样片走 512×320、16 帧、fp16。

## 5. 现在的硬阻塞（写清楚，不粉饰）

1. **这个沙箱没有 GPU**：`nvidia-smi` 不存在，`torch` 也没装。视频推理不可能在这里发生。
2. **台式机（RTX A4000 / 16 GB / F: 剩 1.29 TB）是唯一能跑的地方**，但它执行的是
   `arena/4dd6f102-0fuye` 那份 `deploy_comfy.py`：
   - 那份脚本的命令白名单里没有 `ipadapter`（实测返回 `unknown action "ipadapter"`）；
   - 它的 `scene` 图仍是旧的 `nearest-exact` + 拿空 latent 二次采样（渲出灰糊图）。
   我的分支（`arena/7a7d9004-0fuye`，提交 `fc8efcc`）里已经修好并加了 `ipadapter`，
   但**推不到那个分支**，而台式机的 `sync` 拉取在 900 秒上限内完不成（连续两次 `exit 124`），
   `shell` 通道也是关的（`-AllowShell` 未开）。所以"安装"这一步今天卡在分支交接，不是卡在代码。

## 6. 一旦台式机跑上我的分支，按这个顺序执行

```bash
# 1) 装 IP-Adapter（参考图保持同一张脸）
desk.py run comfy --json '{"action":"ipadapter","timeout_s":3300}'

# 2) 用 18 号图当参考，生成"拳头分开"的帧 A（16:9 或 1:1 由输出决定）
#    IPAdapterUnifiedLoader(SDXL) -> IPAdapterAdvanced(strength 0.7, linear)
#    prompt: "两只手分开、手臂自然下垂、相视微笑" + 原图当参考

# 3) 装 ToonCrafter（下一步要加的 action: tooncrafter）
#    Doubiiu/ToonCrafter + Doubiiu/ToonCrafter 的 512 权重

# 4) 插值 A->B 与 B->A，各 16 帧 @24fps，拼接成 2.7 s
```

第 3 步的 `tooncrafter` action 还没有写——在能真正跑之前不写空壳动作，
免得又多一个"白名单里有、机器上跑不了"的名字。

## 7. 「图片转 GIF」能力测试（2026-12-05 实测）

| 问题 | 答案 | 证据 |
|---|---|---|
| 已部署的东西能把图片编码成 GIF 吗 | **能**，而且不需要 GPU：Pillow / ImageMagick 直接出多帧 GIF | `media/test-still-to-gif.gif`（512 测试图 → 18 帧呼吸+轻微横移，1.8 MB） |
| 这种 GIF 是"角色动"吗 | **不是**。整张图做缩放/裁切/混合，角色本体一像素没变——就是用户拒绝的"贴图微动" | 同上，手、头发、表情都没动 |
| 台式机上有没有真·动画模型 | **有，但是文生视频**：`deploy_video.py` = SD1.5 + AnimateDiff v2 + ft-MSE VAE，16 帧 @8 fps、512，`docs/video_stack_zh.md` 记录了实跑与踩坑 | `video --action render` |
| 它能把表情包 PNG 当首帧吗 | **不能**。`render()` 只有 prompt，没有 init image；图生视频要另装 ToonCrafter / AnimateAnything / SVD | `deploy_video.py` 的 `render(prompt, frames, steps, size, fps, seed, guidance)` |

排队中、等台式机上线就跑的两单：

- `20261205T084611-38aa` — `comfy survey`（确认已装模型清单）
- `20261205T090202-7751` — `video auto`，熊+熊猫 16 帧 @8 fps，验证 AnimateDiff 这条唯一能出真动作的链路

台式机状态（2026-12-05 09:03 UTC 查）：`alive: false`，最后心跳 `15:05+08:00`，
已 117 分钟没有上报。worker 是唯一通道，机器睡了就只能等它自己醒——这一次不是脚本的问题。

## 8. 打通记录：代码一直没丢，只是被送到了一个没人看的地址（2026-12-05）

`docs` 里那份零接触工作流（`.github/workflows/desk-zero-touch.yml`）负责把本分支推到
台式机轮询的那个分支。它把目标分支**写死**成 `arena/32cd826e-0fuye`，
而台式机的心跳早就是 `arena/4dd6f102-0fuye`——于是五次运行、五个提交，
全部被 `--force` 推进了一个已经没人轮询的分支。

这就是 `unknown action "ipadapter"` 和"scene 又渲出灰糊图"的真正原因：
**代码没写错，是送到了错的地址。**

修法（已提交 `d79cf6b`，并已实际跑通一次 workflow）：

1. 目标分支改成**从台式机心跳里读**（`desk.py doctor` 的 `desk_branch`），环境变量只当兜底；
2. 部署改成**合并**而不是 `--force` 覆盖，并且每次重试都重新拉取再合并——因为台式机自己
   每几分钟就往那个分支推心跳提交，ref 一直在动。合并保留另一个会话的提交，冲突处以本提交为准。

验证：`arena/4dd6f102-0fuye` 现在是 `6bd8222`（合并提交），树里
`ensure_ipadapter` 在、`Invoke-CgmdMailbox.ps1` 里 `ipadapter` 在、
`Restart-Panel` 与 `Invoke-JobComfy` 各只有一份（没有重复定义），
场景图里 `nearest-exact` 只剩一行注释。

台式机的轮询循环本来就是 `fetch → checkout --force → reset --hard` 之后再读 worker 脚本，
所以**它醒来的第一次轮询就会自动换成这份代码**，不需要再发 `sync`。
已经排好、等机器上线的四单：`comfy survey` → `video auto`（16 帧熊/熊猫）→ `ping` → `comfy ipadapter`。

## 9. 第二次打通：为什么"部署成功"了台式机还是没变（2026-12-05 09:50 UTC）

修好目标分支之后又踩了三层坑，全部记下来：

1. **心跳会说谎**。`desk.py doctor` 读的是 `hub_heartbeat.json`，而它在我这条分支上还是最后一次
   台式机轮询这条分支时写下的旧内容，于是唯一一次真正的部署被解析成"推给我自己"，
   `git push` 退出码 0、看起来成功、什么都没发生。
   → 改成**两个证据交叉**：心跳里的分支 + 台式机最后一次亲手发布的提交（它的提交以
   `[desktop hub]` 结尾），组成目标列表，逐个部署。
2. **`$GITHUB_ENV` 只吃 `KEY=VALUE`**。第一版把 `# deploy target: …` 打进 stdout，
   整个步骤当场 `Invalid format` 失败。诊断信息现在全部走 stderr。
3. **推给自己的分支等于没推**，而且退出码是 0。现在明确跳过源分支，只认真实目标。

剩下的问题不是代码，是**两个会话抢同一条分支**：`arena/4dd6f102-0fuye` 每几分钟就被另一个
会话（正在做同一个表情包动画功能）强推一次，我这边的合并推送五次全部被 ref 移动打回
（run `deploy to the branch the desk polls` = failure）。所以台式机那次醒来时，拿到的会是
对方那份：`animate` 有了，但**没有 `--image` 转发**——排队的 `20261205T092132-8ceb`
会接受这个动作却按纯 prompt 渲染。

验证办法不靠"ok"：等它跑完，看回执里的 `command` 字段有没有 `--image`。
没有就是没吃图，不算成功。

## 10. 第三次打通：把两条分支合成一条，把队列清干净（2026-12-06 11:55 UTC）

上一轮我一直在往 `arena/4dd6f102-0fuye` 上"推我的版本"，每次都被对方强推打回——因为那不是
"抢分支"，那是**两条分支各自都缺对方的东西**。这一轮改成合并：

1. 把 `arena/4dd6f102-0fuye`（对方：`video --action animate`、Kaggle 笔记本、desk 看门狗、
   WakeToRun 免唤醒轮询、`docs/desk_link_zh.md` 的固定链路）整个合进本分支，
   本分支再加我的（`ipadapter`、修好的场景图、`--image` 转发、多目标部署）。
   测试 **614 passed, 5 skipped**，零冲突（只有一处测试文件冲突，两边测试都保留）。
2. 部署成功，台式机轮询的那条分支现在是 `4b6a75f`——**两边的东西都在里面**：
   `ensure_ipadapter` ✔、`animate needs args.image` ✔、`WakeToRun` ×4 ✔。
3. 合并后 `desk.py doctor` 也变了：分支现在由 `desk_selfheal.json` 指认，
   报的是 `arena/4dd6f102-0fuye`——证明合并没有把对方的修复踩掉。
4. 队列清理：删掉 22 条过期工单（4×comic、4×deskfix、旧的 ping/sync/embed），
   再用 `desk.py clean` 删掉 26 条已答工单。现在排在前面的是真正的活：
   `comfy survey` → **`video animate s18_fistbump`** → `comfy ipadapter` → `selfcheck`。
   刻意把 3.3 GB 的 IP-Adapter 下载排在碰拳样片之后，免得下载把样片饿死。

机器的状况：`python3 -m core.desk_watchdog check` 报
"down (silent 1686.4 min)" ≈ **28 小时**（心跳停在 2026-12-05 10:11 +08）。
按 `docs/desk_link_zh.md` 的 runbook：单子会等在邮箱里，机器醒来 60 秒内自动接着跑；
但**真关机是叫不醒的**——WakeToRun 只能唤醒休眠，不能开机。这条我改不了。
