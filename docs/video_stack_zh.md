# 台式机上的文生视频：选型、安装、出一段测试片

> 目标：**不在这台机器上敲任何命令**，让 0fuye 的零动作链路把视频栈装好、渲染一段测试视频、
> 并把片子送出来（回执 → 我的工作区 → 谷歌硬盘）。
> 硬件：`DESKTOP-IEUDGS5` / RTX A4000 **16 GB** / 48 核 / Win10 19045 / 驱动 596.71 / CUDA 12.8 驱动。

## 1. 为什么是 AnimateDiff（而不是 Wan 2.1 / LTX / SVD）

| 方案 | 权重 | 16 GB 够不够 | 装它要下载多少 | 结论 |
|---|---|---|---|---|
| **AnimateDiff v2（SD1.5）** | 运动模块 1.68 GB + SD1.5 4.27 GB + VAE 0.33 GB | 512×512×16 帧峰值 **6–8 GB** | **0**（三个权重已经在本机并校验通过） | ✅ 选它 |
| Wan 2.1 / LTX-Video | 8–30 GB | 勉强/不够 | 8–30 GB（这条链路 1.8 MB/s，等于 1–5 小时） | 以后再说 |
| Stable Video Diffusion | 9.5 GB，图生视频 | 够 | 9.5 GB | 需要首帧图，不适合"从一句话出片" |
| ComfyUI + AnimateDiff-Evolved | 同 AnimateDiff | 够 | 同 AnimateDiff + 自定义节点 | 图形工作流，无头跑要额外做 workflow |

也就是说：**已经下好的三个权重，正好就是 AnimateDiff 的全部输入**。
唯一要新下的东西是 **PyTorch 的 CUDA 版**（Windows 上 PyPI 的 torch 是 CPU-only，必须走
`download.pytorch.org/whl/cu121`）。

参考：AnimateDiff v2 在 512×512×16 帧、8 GB 卡上可用；768px 需要 12 GB+；
官方 README 对 SDXL 版写的是 ~13 GB（我们不碰）。

## 2. 三个"这条链路特有"的坑，已经写进 `deploy_video.py`

1. **2.4 GB 的 torch wheel 单条连接必断**（实测每个连接 1–13 MB 就被掐）。
   所以走的是 `deploy_models.parallel_download`：8 MB 一段、6 连接、`.part` + `.ranges.json`
   记账、跨运行续传；下完整了就 `pip install --find-links <本地缓存> torch==x.y.z+cu121`。
   和模型下载共用同一套已经 30 条测试覆盖的代码。
2. **ffmpeg 没装，装它要管理员**。`imageio-ffmpeg` 的 wheel 里自带一个静态 ffmpeg 二进制，
   编码走它，不碰系统 PATH、不弹 UAC。**顺带把 `deploy_comic.py` 那条"video: not produced"
   也一起解决了**（回执里会写 ffmpeg 的实际路径）。
3. **desk 只能发布文本**。所以渲染完的 mp4 由脚本读回、`sha256` 记账，
   小于 `--embed-max-bytes`（默认 1.2 MB）就把 base64 塞进回执——片子不需要进仓库、
   不需要台式机持有任何云盘 Token，最后由我这侧从回执里解出来再上传。

## 3. 怎么触发（零人工）

```bash
# 装 + 渲染一段 + 把片子塞进回执；预算 70 分钟，超预算就 deferred，下一单接着来
python3 tools/desk.py run video --timeout 4200 --no-wait \
  --json '{"action":"auto","frames":16,"steps":12,"size":512,"fps":8,
           "prompt":"a paper boat drifting down a rainy neon street, cinematic, 35mm"}'
```

三档 `action`：

| action | 做什么 | 典型耗时 |
|---|---|---|
| `survey` | GPU / 驱动 / torch 是否有 CUDA / ffmpeg / 三个权重 / 盘余量 | 3 s |
| `install` | pip 小包 → 2.4 GB CUDA torch（分段续传） | 首次 25–40 min，之后 0 |
| `render` | `MotionAdapter.from_single_file(mm_sd_v15_v2.ckpt)` + `StableDiffusionPipeline.from_single_file(SD1.5)` + `AnimateDiffPipeline.from_pipe(...)` → 16 帧 → mp4 | 1–3 min |
| `auto` | 三者串起来；装不完就 `deferred`（`ok`，不是 `fail`） | — |

## 4. 第一次真跑踩到的三个坑（都写进代码了）

| 现象 | 根因 | 修法 |
|---|---|---|
| `install 0/2`，`No matching distribution found … (from versions: none)` | 这台机器的 `pip.conf` 指向一个**什么都不返回**的镜像 | 不再继承配置：`pypi.org` → 清华 → 阿里 → 配置值，逐个试，每次结果都写进回执 |
| `no cp312 wheel` | pytorch 索引页的每个 href 都带 `#sha256=…`，正则要求 `.whl"` 结尾，于是一个都匹配不上 | 允许 hash 片段；同时读 cu121/cu124/cu126 三页；失败时回执里写出每页的 href 数与字节数 |
| 渲染 `MotionAdapter requires torch>=2.6` | 装到的是 cu121 线的 **torch 2.5.1**（这条线到 2.5.1 为止），而最新 diffusers 要 2.6+ | **按已装的 torch 钉 diffusers**（<2.6 就装 `diffusers<0.33`）；渲染若仍报这个错，自动降级后重试一次——"相信报错"，而不是预先猜版本 |

| 渲染 `OSError: Unable to load weights from checkpoint file for mm_sd_v15_v2.ckpt` | diffusers 0.32 的单文件加载器读不了这个 pickle | 自动改用**同一份权重的 diffusers 格式副本**（`guoyww/animatediff-motion-adapter-v1-5-2`，1.7 GB，走同一套断点续传）；只在单文件失败时才下载，成功则不花这 1.7 GB |

| 渲染第二个尝试 `AttributeError: module 'torch' has no attribute 'accelerator'` | 把 diffusers/transformers 钉到老版本去迁就 **torch 2.5.1**，等于让整条生态往回退；现代 transformers 用到的 `torch.accelerator` 是 2.6+ 才有的 | 决定**升级 torch**：索引页按 cu126 → cu124 → cu121 读，取最新 wheel；装的 torch <2.6 且存在更新 wheel 就升级（记录 `upgrade_from`），升级后版本钉自动解除；只有"确实没有更新 wheel"时才保留旧 torch + 钉住那一对 |

### 本机装好的版本组合（2026-12-02 实测）

```
torch 2.5.1+cu121 (cuda=True) | diffusers 0.32.2 | transformers <5 (被钉住)
accelerate 1.16.0 | imageio 2.38.2 | imageio-ffmpeg 0.8.2 | safetensors 0.8.0
GPU: NVIDIA RTX A4000 16376 MiB / driver 596.71
```

## 4.5 第一段真片（2026-12-02 实测，不是预期值）

第 11 次派单 `20261202T082931-9cf3`，`status: ok`，总耗时 **220.81 s**：

```
survey : NVIDIA RTX A4000, torch 2.14.1+cu126 cuda=True, ffmpeg yes, models 3/3, 1.2 TB free
install: 2/2 step(s) ready        (torch-cuda present 2.14.1+cu126, runtime-packages present)
render : 543.0 KB, 16 frames, 196.2s, peak 5.8 GB VRAM
```

| 项 | 值 |
|---|---|
| 文件 | `F:\cgmd\video\render-20261202-162956\test-clip.mp4` |
| 大小 / sha256 | 555 989 B / `84360b38…a681222a58c` |
| 参数 | 512×512, 16 帧, 8 fps, 12 steps, seed 42, guidance 7.5 |
| adapter | `diffusers-format`（`F:\cgmd\models\AnimateDiff\motion-adapter-v1-5-2`） |
| 耗时 / 显存 | 196.2 s / 峰值 5.78 GB（16 GB 卡余量充足） |
| base64 | 741 320 字符，小于 4 MB 上限，随回执一起回传 |
| 副本 | 工作区 `media/video-tests/test-clip-20261202T082956.mp4`；Google 云端硬盘 `cgmd-video-tests/cgmd-test-clip-20261202T082956.mp4` |

回执里的 `mp4_base64` 解码后与 `sha256` 一致，`ftypisom` + `moov` + `mdat` 齐全，
所以这不是"写了个空文件就算成功"。

## 5. 守卫没变

`kind: video` 和 `kind: comic` 是同一把锁：`allow_shell` 仍然是 `false`，
能启动的程序只有仓库里的 `deploy_video.py`，参数全部来自白名单/数值 clamp，
prompt 去掉引号与换行并截断 300 字符，所有产物落在 `F:\cgmd\video\` 与
`F:\cgmd\runs\video-<stamp>\`，仓库里不会出现大文件。
测试：`tests/test_video_kind.py`（7 条）+ `tests/test_deploy_video.py`（13 条）。

## 6. 回执里会看到什么

```json
{
  "action": "render",
  "ok": true, "path": "F:\\cgmd\\video\\render-20261202-153000\\test-clip.mp4",
  "bytes": 412345, "sha256": "…", "frames": 16, "fps": 8, "size": 512,
  "seconds": 47.2, "peak_vram_gb": 7.8, "device": "NVIDIA RTX A4000",
  "embedded": true, "mp4_base64": "…",
  "summary": "render: 402.7 KB, 16 frames, 47.2s, peak 7.8 GB VRAM"
}
```

`embedded: false` 时回执会明说"片子比回执能带的更大"，不会假装成功。
