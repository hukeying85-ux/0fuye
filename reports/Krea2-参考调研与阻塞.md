# Krea 2 与抖音参考：调研记录

记录时间：2026-12-09（UTC）。这是调研和现状，不是部署或复刻完成证明。

## 参考内容与原片状态

- 教程视频：https://v.douyin.com/fsubHUc4TYA/ ，重定向到 https://www.douyin.com/video/7702027727570855346 。页面只显示“视频数据加载中”，没有取得视频。另一调查分支 `arena/e82f33bb-0fuye` 的 `reports/krea-reference-diagnostics.json` 记录 yt-dlp 请求需要新鲜 cookies，视频文件为空。请勿在聊天或仓库提交 cookie。
- West·Trail 图文：https://v.douyin.com/R2s9yRnAcN8/ ，重定向到 https://www.douyin.com/note/7715806010144869686 。页面显示 8 张图；此前调查诊断报告列出了 8 张大尺寸 WebP，但抓取采用页面回退、混入头像及推荐图，并不能证明这些文件是作者上传原始文件或全部一一对应。文件本身不在本分支，尚未传入网盘。
- 胡桃目标：https://v.douyin.com/so93kOotUVg/ ，页面 https://www.douyin.com/note/7709428439875227240 ，文案“少女的心事是不融的雪”，标注胡桃、原神、插画、壁纸。不能仅根据文案宣称已精确复刻。
- 该仓库 `inbox/20261209T022744-2e1f.json` 和 `inbox/20261209T022745-af90.json` 已有两个原片抓取任务；尚无本分支的成功结果。参考项目 `xw520xg/craft-anything` 的 `arena/2fb40fb4-craft-anything` 分支含图文抓取脚本及 Actions workflow，YouTube workflow 明确指出 CI 可能被反机器人验证阻挡；它建议采用上传者公开提供的文件，而非保证直接下载成功。脚本回退抓取网页图片时应过滤头像、推荐图并核对数量、尺寸、哈希和画面；页面版本不等于原始上传文件。

## West·Trail 公开说明的参数

帖子原文列出：Krea 2 Turbo `krea2_turbo_nvfp4`；Qwen3-VL 4B FP8 文本编码器；`qwen_image_vae`；采样器 `res_multistep`、`simple`、10 steps、CFG 1.0、AuraFlow Shift 3.1；4x-AnimeSharp 放大，输出 3840×2160 / 2160×3840。公开页面没有完整提示词、种子或可核实 LoRA 清单；不能保证完全复现。Shift 3.1 是作者声称的设置，不应盲目叠加到自动 shift 的模型加载器上；先做无额外 shift 的基线，再单独验证实际节点是否覆盖或叠加。

## 部署资料

- 官方仓库 https://github.com/krea-ai/krea-2 ：Turbo 官方推理示例为 8 steps、CFG 关闭、mu 1.15；官方原生推理 CFG=0 与 ComfyUI 的 CFG=1 均表示不使用 classifier-free guidance，不能机械照抄。权重使用 Krea 2 community license，使用前阅读许可。
- ComfyUI https://github.com/Comfy-Org/ComfyUI ；模型包 https://huggingface.co/Comfy-Org/Krea-2 。候选组合为 Turbo diffusion model、Qwen3-VL 4B encoder 和 Qwen image VAE；需要根据台式机操作系统、显卡与显存选格式。NVFP4 是否适配必须实测，不应假设所有显卡支持。
- 社区方案 https://github.com/Bambushu/krea2-turbo-mac 列出基础 ComfyUI 节点、8 steps / CFG 1 / euler / simple；这是通用基线而不是 West·Trail 参数，Mac 注意事项不自动适用于 Windows/NVIDIA。
- YouTube 入门： https://www.youtube.com/watch?v=jVM95OweJpE （Krea 2 Turbo，低显存）； https://www.youtube.com/watch?v=kvj-EXcnsNA （ComfyUI、文生图与放大）。这些是待进一步查看的教程，未获取或核验其完整视频及工作流。

## 台式机与后续步骤

当前工作区的 `DESKTOP-DOWN-HOLD-GPU.md` 报告台式机显示异常且 GPU 任务处于保留状态。此记录不等于实时在线检测。当前沙箱不是台式机，未证明与台式机连通，也未实测 GPU。不要自动解除 holding 中 GPU 作业；先获得用户确认屏幕及显卡已恢复，再通过现有轻量 ping/selfcheck 确认连接、显卡/显存、磁盘与 ComfyUI 状态。

1. 获取可合法使用的教程原视频和图文源文件，核对 8 张图与胡桃目标图；必要时请用户直接上传或提供作者允许下载的文件。勿上传私人 cookie。
2. 台式机状态确认后，依显卡选择官方兼容权重，下载模型到 ComfyUI 对应目录并检查文件完整性及许可。
3. 先用官方 8 步基线验证出图，再单独测试作者的 10 步和 shift、放大参数；记录模型版本、prompt、seed、分辨率、运行结果。
4. 与目标图逐张对比构图、角色、配色及细节，保留原图、工作流、生成图和差异记录；完成后上传用户指定的硬盘位置。
