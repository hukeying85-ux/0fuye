# Krea 2 与抖音复刻：前期调研

## 对照分支的真实方法

- [参考分支一](https://github.com/xw520xg/craft-anything/tree/arena%2F642ec889-craft-anything)；[参考分支二](https://github.com/xw520xg/craft-anything/tree/arena%2F2fb40fb4-craft-anything)。第二个分支的 `scripts/fetch_douyin_original.py`：短链解析 → 页面 SSR 图片列表 → 尝试去掉 `~tplv-` 模板、保留签名参数 → 签名模板 URL 回退 → Playwright 抓详情响应；记录 manifest 和诊断。去模板不代表对每篇帖子都能取到未经处理的原始文件，必须实际验证状态码、图片格式、尺寸和哈希。
- 第二个分支 `docs/youtube-replica-method.md` 记录：GitHub Actions 上 yt-dlp 遭反机器人和地区限制；该案例使用作者在视频说明中提供的 Google Drive 文件，再用 ffmpeg 抽帧。这是案例特定的备选来源，不是所有 YouTube 视频的通用取源方法。
- 参考项目自己的 `douyin/replica-7677156289239059746/README.md` 说明母图为 768×1376，再用 Lanczos 放大至 1728×3840；因此该案例不能证明交付图为原生 1728×3840。参考案例的构图也明确是同角色新构图，不是逐张一一复现。

## 模型和教程

- [Krea 官方代码](https://github.com/krea-ai/krea-2)：Turbo 是 8 步推理模型；RAW 是未蒸馏基座，官方建议用 RAW 训练 LoRA、Turbo 推理。注意权重采用 Krea AI Community License，使用前应核对条款。
- [ComfyUI 官方 Krea 2 文档](https://github.com/Comfy-Org/docs/blob/main/tutorials/image/krea/krea-2.mdx)：本地 Turbo 建议使用 `diffusion_models/krea2_turbo_fp8_scaled.safetensors`、`text_encoders/qwen3vl_4b_fp8_scaled.safetensors`、`vae/qwen_image_vae.safetensors`，官方模板为 8 steps、CFG 1、Euler/simple。它不是 SDXL checkpoint，不能仅将文件塞入 SDXL checkpoint loader。官方另有风格参考工作流，使用专用 int8 模型和参考 LoRA；风格参考不等于保证人物身份完全一致。
- [Windows 部署教程，Matt Farmer AI](https://www.youtube.com/watch?v=HQVsoT-Xd-U)：介绍本地模板、依赖下载与缺少 LoRA 的排查。视频描述和字幕可读，不代表已在目标机器执行。
- [8GB 显存教程，bigboss97](https://www.youtube.com/watch?v=jVM95OweJpE)：使用 FP8 模型；通过 VAE 编码参考图并调整 denoise 进行图生图，能影响构图，但作者也指出这不是专用图像编辑模型。
- [Nerdy Rodent：参考图与放大](https://www.youtube.com/watch?v=gxNilmJ9dK0)：视频说明介绍参考图、图生图、局部重绘及放大，相关方法有待本机验证。

## 本机现状与下一步

- 历史机器回执显示 RTX A4000、16376 MiB 显存；旧 ComfyUI 调查只有 SDXL 和 SD1.5，Krea 2 尚未部署。最近 desk doctor 显示 heartbeat 存活、idle。实际显存余量、ComfyUI 版本和下载可达性仍需再次实测，FP8 能否在本机运行不能仅由显存数字保证。
- 目标 `https://v.douyin.com/so93kOotUVg/` 解析为 note `7709428439875227240`。现有抓取结果为 3 张，尺寸分别为 1440×1632、1440×1632、2541×1440；是否是该帖全部图片及是否原始分辨率尚未证实。不得将其标成原片原始字节。
- 先尝试参考分支的带签名模板、详情响应抓包等路径，并比较不同候选的尺寸、字节与 hash。不要假定改写 CDN 模板仍能通过签名；把失败和回退写入回执。
- 更新或隔离安装兼容 Krea 2 的 ComfyUI，验证模型下载及 GPU 后，先做一张生成样片：参考图控制构图、人物特征，检视角色、服饰、构图、光线与效果，再决定是否批量。LoRA/参考图均不能保证人物一模一样。
- 官方建议 Turbo 每边约 1024–2048；1728×3840 超出建议范围。按需先在支持区间生成、再放大或分块细化，明确标记生成尺寸和放大方式，不将放大图称为原生高分辨率。最终可按要求输出 1728×3840 PNG 与 4096×2160 联系表，前提是效果经样片验证。
- 另外两个 Krea 抖音链接的具体画面和参数尚未核验，不能声称已经达到同等视觉效果；应先取源、逐项对照。
