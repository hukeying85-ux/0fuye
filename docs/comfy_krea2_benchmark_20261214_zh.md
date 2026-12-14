# 本机 ComfyUI / Krea 2 实测（2026-12-14）

## 范围与环境

- 桌面 `DESKTOP-IEUDGS5`，NVIDIA RTX A4000 16 GB（16,376 MiB），48 核，用户 `BNI`。桌面轮询 `arena/4e1c3d5c-0fuye`；本次未切换轮询分支或重装桌面基座。
- 工单 `20261214T071416-dbcb`：`ok`，`ready=true`，GROMACS 2025.1，bridge 8765，0.73 秒。此 ping 只验证连通性，不代表视频生成速度。
- `20261214T075224-a001`：`ok`，调查 2.9 秒、工单 3.16 秒。ComfyUI `F:/apps/ComfyUI`，模型 `F:/cgmd/models/ComfyUI/models`；SDXL 与 v1-5 模型存在，8188 当时关闭，1438.6 GB 空闲。调查耗时不代表生成速度。

## Google Drive 参考与一致性

- `121_烦恼洗衣机.png`：768×1376，参考文字“烦恼洗掉！”、“快乐烘干！”。Drive、本地 `google_drive/121_烦恼洗衣机.png`、桌面 `media/refs/yierbubu/round13/ref121.png` 的 SHA-256 均为 `b16c16ada9e3b1effb13c2bc63ad894d3001c6ea99d3f00ed45153a0815fb913`。
- 原视频 `d4a4b4535dbaf5b7eba8e0e138716ea5.mp4`：576×1280，6.2917 秒。Drive、本地、桌面 `media/refs/ref-bear-panda-6s.mp4` 的 SHA-256 均为 `16372bd038ae936b6d65c40e92a5e42ab43eceb8b02926012d812e148fc07b7f`。
- 本轮 Krea 的参考是上述 121 图片；AnimateDiff 图生尝试的参考是 `stickers/anim/s18_fistbump.png`（猫耳双人碰拳），不是 121。文生视频对照使用海滩棕熊、白熊猫与蓝手机的提示词，不是参考图驱动的视频。

## ComfyUI：已有视频逐帧 4K 放大

| 项目 | 本轮实测 |
| --- | --- |
| 工单 | `20261214T075224-a004`，`ok` |
| 输出 | 151 帧，24 fps，3840×2160，15,649,853 字节 |
| 内部处理 | 355.9 秒，约 2.36 秒/帧 |
| 工单总计 | 383.06 秒，约 6 分 23 秒（含启动/检查） |
| 输入与裁切 | 576×1280 竖屏，中心 16:9 裁切 `576:324:0:478`，未保留竖屏上下部分 |
| 模型/流程 | `4x-UltraSharp` 逐帧放大，再 Lanczos 缩放到 3840×2160，H.264，原片音轨映射；不是视频生成或全幅竖屏放大 |
| 桌面输出 | `F:\cgmd\runs\comfy-20261214-160838\preview\frames-4k.mp4` |
| 桌面回执报告的完整文件 SHA-256 | `edbe9221d8db52315ab56a660b00d4adc4a52fe723962d48c67bdd5283459f17`（工作区尚未取得完整文件，未独立验证） |

- 对 6.29 秒素材，耗时约 6 分 23 秒，离实时处理很远，适合离线放大。
- 已打开本轮中间帧：2304×1296，是 4× 模型输出的中间 PNG 经 JPEG 传输所得，并非最终 3840×2160 视频帧。与 Drive 源片中心裁切做 4× Lanczos 对照，角色与构图未明显漂移；棕熊轮廓、熊猫面部/手部黑线、手机边缘更清晰，细节有锐化感，原片水印仍在。完整视频前 8 MB 已收到，FFmpeg 可识别 H.264 3840×2160/24 fps、6.29 秒及 AAC 音轨；后段原工单及第一小块重试分别等待 1800 秒仍无回执，另外两小块已排队。完整 SHA-256 与解码待完成。

## Krea 2：参考图实际复刻

- 成功工单 `20261214T080702-a009`：3/3，768×1376，10 steps，CFG 1，`res_multistep` / `simple`，shift 3.1。模型 `krea2_turbo_fp8_scaled.safetensors`、`qwen3vl_4b_fp8_scaled.safetensors`、`qwen_image_vae.safetensors`。
- 批次 218.2 秒，工单 218.86 秒。回执没有单列首次模型加载耗时；128 秒不能全归为采样。后两图可作本轮参考速度。

| denoise | seed | 耗时 | 视觉结论 | SHA-256 |
| --- | --- | ---: | --- | --- |
| 0.18 | 88121004 | 128.48 秒 | 最接近，构图、角色、两气泡及中文大体保留；线条略软，顶部有轻微变化 | `0125d78fbfdd44f775402e3408f901991c6715ea83fa658ccfd11f5bead9423d` |
| 0.28 | 88121001 | 32.15 秒 | 洗衣机/道具细节已漂移 | `f70ceb37e657c33fc99e13e46921a5f43b03e1022711d13c4f3c7351a67833de` |
| 0.42 | 88121002 | 40.20 秒 | 文字与角色明显漂移 | `a369d858bc6cd67404bd80531bbf028510be245ad6724dff914a859e60dd9406` |

- d18 对参考的像素差：MAE 7.758/255，RMS 18.363，PSNR 22.85 dB；d28 为 10.969 / 24.778 / 20.25 dB；d42 为 18.676 / 37.371 / 16.68 dB。指标仅辅助，非画质评分。d18 原始输出不是零误差交付；放大对照后，两句中文可辨，字体/位置仍有轻微差异。
- 为满足文字约束，另做了明确的后处理交付 `scratch/desktop-benchmark/krea2_d18_text_preserved.png`：仅把 Drive 原图的两个气泡（含原文字与轮廓）覆盖到 d18，场景与角色仍是 Krea 生成；不是模型原始输出。768×1376，SHA-256 `a8cc142a587bfea5781e69bd5025a5ddc207f9a33888ebb2c3d4f46df6c1b339`。
- 另一个工单 `20261214T075224-a002`：首 prompt `1acff850-641b-4255-a08a-23cda0ab854b` 排队后 76.27 秒超时；共享预算后只余 120 秒，第二张未开始。工单 120.89 秒，脚本 120.29 秒。模型存在、源图哈希正确；这是超时，不等于本轮生成失败，也不代表正常首图耗时。
- 历史不可混入本轮：历史 Krea 第 13 轮 20 张仅完成 8；121A 192.91 秒、121B 40.19 秒、122A 188.43 秒、122B 36.40 秒。第三轮 10 张选定采样 920.43 秒，交付 1536×2304 为 Lanczos 插值，角色一致性未通过。历史 4K 产物及视频兜底 2 秒同样不能代表本轮。

## AnimateDiff

- 图生工单 `20261214T075224-a003`：16 帧、512×512、8 fps、20 steps、strength 0.45、seed 88121003。脚本 167.6 秒、工单 167.88 秒，失败；错误为 `65536` 与 `4096` 的张量维度不匹配，未产出视频。
- 已定位为自定义图生脚本没有把 CFG 提示词条件按帧重复。当前会话分支已修复并增加 16 帧回归测试；已核对桌面轮询分支 `arena/4e1c3d5c-0fuye` 的脚本仍是旧版（没有 `repeat_interleave`），因此未在桌面重跑，也未切换轮询分支。
- 标准文生对照 `20261214T082100-a007`：16 帧、512×512、8 fps、20 steps、seed 88121005，海滩棕熊与白熊猫、棕熊持蓝手机、无文字水印。独立等待 1800 秒后仍无桌面回执；这不是生成失败，尚不能报告实际速度或质量，也不等同于参考图驱动的视频。

## 代码与验证

- 当前分支修复 `skills/cgmd-hub/scripts/deploy_video.py` 的每帧条件重复，以及 `skills/cgmd-hub/runner/Invoke-CgmdMailbox.ps1` 的独立工单预算、长 JSON 不按终端宽度换行。
- 本地执行 `PYTHONPATH=scratch/desktop-benchmark/pydeps python3 -m pytest -q tests/test_deploy_video.py tests/test_video_kind.py tests/test_hub_mailbox.py tests/test_desktop_pipeline_kind.py`：74 passed。此环境没有 `pwsh`，不能本地执行 PowerShell；桌面是否实际采用新脚本尚未确认。
