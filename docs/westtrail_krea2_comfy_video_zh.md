# West·Trail：Krea 2 新图 → ComfyUI Wan 视频

## 参考与范围

- Google Drive 参考目录：<https://drive.google.com/drive/folders/1DOQDRohglpRxVTZ7OnTLWxqe64r2C0JT>。
- 八张参考均已列出；本地 `media/refs/douyin/20261209-103206/原片_01…08_*.jpg` 的 SHA-256 与 Drive 的 `取源说明.txt` 一致。它们是平台 `variant: template` 候选，不能证明为作者原始上传字节。
- 这次不是复用历史产物。先由本机 Krea 2 生成新图，再以新图作为 ComfyUI Wan 2.2 TI2V-5B 的首帧；视频动作提示词由助手编写。历史文件只用作对照。

## 为什么之前本地模型效果不好

1. **旧的 West·Trail 八张最终图没有使用 LoRA。** 历史回执显示：1792×1008（第 8 张 1792×1024）、denoise 0.45、10 步、`res_multistep`、shift 3.1、同一个 seed、`loras: []`。教程展示的是多 LoRA 链；本地实际只验证下载了 `anime_in_real` 和 `masterpiece`，`NIJISIS` 和 `kazutake` 的历史下载返回 401。不能把教程示例当作本机已部署的完整链路。
2. **旧提示词有错配。** 如 ref01 提示词写了白百合和蝶翼，但 ref01 主要是红花、黑发、深背景；ref04 写了“holding a peacock feather fan”，实际参考是孔雀羽饰遮住下半脸。提示词与图不一致会把模型推向错误元素。旧提示词又大量重复 `masterpiece, best quality, very aesthetic`，但没有针对画面的构图、材质与光影优先级做精细描述。
3. **旧图不是纯复刻，也不是纯创作。** `denoise 0.45` 既足以改变五官、发丝和饰品，又不足以让模型完全重新设计画面；历史对照可见脸型和发丝明显变化。参考图是高细节候选，不能反推其原始模型、采样器或后处理；本地是 Krea 2 Turbo FP8 权重，不能承诺与参考完全相同。
4. **4K 像素数不等于质量。** 历史 ref01 的 3840×2160 原生测试确实跑过（528.71 秒），但八张最终图大多是 1792 宽；部分 4K 是 Lanczos 交付放大。旧的 `comfy video4k` 则只是逐帧放大已有视频，不是生成视频。
5. **旧 AnimateDiff 图生失败不是 Krea 2 图像质量问题。** 当时 `65536` 与 `4096` 的张量不匹配，未产出视频；本分支修复了条件重复并通过本地测试，但不能据此声称桌面已经验证。旧 `video` 路径也是 SD1.5 + AnimateDiff，不是本次的 ComfyUI Wan 图生视频。

## 新生成方案

### Krea 2 生图

- h001：ref08，1792×1024，denoise 0.38，12 步，seed `88121508`。
- h002：ref08，3840×2160 原生，denoise 0.32，10 步，同 seed；不是放大。
- h003：ref04，1792×1008，denoise 0.38，12 步，seed `88121504`。
- h004：ref01，1792×1008，denoise 0.38，12 步，seed `88121501`。
- 全部 `res_multistep` / `simple` / CFG 1 / shift 3.1；使用已验证的 `anime_in_real` 0.7 + `masterpiece` 1.0。主视觉引导是 ref08 的银发、蓝眼、白百合、红玫瑰、蝶翼和冷暖对比；ref04/ref01 用作不同风格对照。八张已全部查看，不把八张输入误称为一次多图条件注入。

ref08 提示词（英文，提交给 Krea 2）：

> An original cinematic anime fantasy portrait of an elegant adult woman with silver hair and clear blue eyes, white lilies and crimson roses, translucent iridescent butterfly wings, dark teal night, fine flowing hair strands, luminous skin, intricate gold filigree and pearls, deep layered shadows, warm side light and cool blue rim light. Three-quarter close-up, airy negative space, poised expression, detailed eyelashes, clean readable silhouette. Kani2reR, masterpiece, very aesthetic.

完整参数及提示词保存在 `results/cgmd/krea2/specs/west_new_01.json` 至 `west_new_04.json`；工单只引用短路径，避免 Windows PowerShell 在读取长 JSON 行时截断。

### ComfyUI Wan 2.2 视频

- h005：检查/断点续传安装 Wan 2.2 TI2V-5B、UMT5 文本编码器、Wan 2.2 VAE；仅使用官方 Comfy 工作流所列权重。
- h006：从新 Krea 图自动选首帧，优先 ref08 原生 4K，再 ref08 1792，最后 ref04/ref01。不会选择历史 West·Trail 产物。h007/h008 会把新视频和新 ref08 图复制到桌面 Google Drive 同步目录；云端仍须核验。
- ComfyUI 原生视频：1024×576、49 帧、24fps、20 步、`uni_pc` / `simple`、CFG 5、shift 8；约 2.04 秒。使用 `Wan22ImageToVideoLatent`、`KSampler`、`CreateVideo`、`SaveVideo`，不依赖自定义视频节点。
- 4K 交付：对新视频逐帧做 `4x-UltraSharp`，再 Lanczos 到 3840×2160；明确标为非原生 4K。若放大失败，原生视频仍保留。

视频动作提示词（英文）：

> A slow cinematic push-in on the silver-haired woman; hair and butterfly wings move gently in a soft breeze, petals drift, jewels catch shifting rim light, eyes blink once, subtle breathing; preserve her face, hairstyle, flowers and composition, steady camera, smooth natural motion, no rapid movement.

负面提示词：`blurry, flicker, frame jitter, face morphing, identity change, extra fingers, deformed hands, duplicate faces, warped eyes, distorted jewelry, watermark, subtitle, text, logo, overexposure, flat lighting, static noise`。

## 状态与验收

- 本分支实现已通过本地单元测试；桌面执行结果必须以 `hub/mailbox` 回执、实际 PNG/MP4 和 SHA-256 为准。尚未把新视频说成已生成或已上传。
- 旧视频原始上传是另一项未完成任务，不与新视频混淆；旧历史备用与 Lanczos 备用不算本轮 Comfy 原文件。额外增加了桌面侧 Drive 同步目录复制工单 `g002a`：只复制 SHA/大小匹配的原片到 `I:\我的云端硬盘\CGMD_交付\comfy4k-current-original.mp4`；复制成功也不等于云端已同步，必须再用 Google Drive 核验。

### 2026-12-15 恢复进展（15:23 北京时间）

- 台式机仍在轮询 `arena/4e1c3d5c-0fuye`。最新自愈报告 `14913531`：poll 任务 `Ready`，但 `mailbox worker exit ` 没有退出码；worker 报告停在 `2026-12-14 16:59:23+08:00`，年龄 1,344.1 分钟。`hub/mailbox` 最新 `d8599164`，`g000/g002a/h001–h008` 仍没有回执。
- 当前分支提交 `81cde193` 改为直接启动 PowerShell worker（不经过 `cmd.exe` 的共享 `.cmd`），显式拒绝空退出码，记录 stdout/stderr 和超时，并在失败时发布 mailbox 日志。相关本地测试 124 项通过，另 55 项桌面/监控测试通过；这不是台式机运行证明。
- Google Drive 精确查询 `comfy4k-current-original.mp4` 和新交付名 `west-trail-wan-4k.mp4` / `west-trail-krea2-ref08.png`，均为 0 个结果。旧原片仍未取回；新图、新视频尚未生成或上传，不能用历史备用冒充。
- `g000` 已是优先切换工单，要求台式机切到本分支；尚未重新排单。旧原片 1 MB 分块监控仍在运行。当前沙箱不会直接覆盖台式机正在轮询的另一条分支；修复已推到本分支，等待桌面实际加载。

### 2026-12-15 恢复进展（15:48 北京时间）

- 台式机最新自愈提交 `6853a925`，报告 `repaired (poll-task)`，但 15:47 日志仍为 `mailbox worker exit `（空退出码）；worker 报告年龄 `1,369.1` 分钟。`hub/mailbox` 仍 `d8599164`；`g000/g001/g002a/h001/h005/h006/h007/h008` 仍无回执。旧原片 watcher 仍 `running`，仅有 `first=8000000`，未取回完整原片。
- 当前分支又补了独立 watchdog 直接拉起 worker、进程去重、worker 文件锁、空闲报告每小时刷新，以及 `Recover-CgmdMailbox.ps1`（只运行已有工单，不重新排单、不强推）。本地 86 项桌面/监控测试与 151 项相关测试通过；当前沙箱没有 Windows PowerShell，未做原生执行。台式机尚未加载补丁，不能把本地测试当成桌面恢复。
- Tailscale connector 返回 `unsupported`；沙箱无 Tailscale 客户端/路由。历史 `100.84.137.117`、`100.109.207.34` 及其他历史地址的 18 个端口探测全超时；这不证明台式机离线，Git 心跳仍活跃。你自己已加入 tailnet 的终端可用 `tailscale ssh Administrator@100.84.137.117`；桌面上的一次性恢复命令见 `docs/desk_selfheal_zh.md` 第 6 节。
