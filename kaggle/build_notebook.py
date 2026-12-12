#!/usr/bin/env python3
"""Build kaggle/animate_stickers.ipynb from the cells below.

Why a builder and not a hand-written .ipynb: the notebook is ~400 lines of
JSON with escaped code inside; editing that by hand is how a stray comma eats
an afternoon.  Edit the cell sources here, run this, commit both files.

    python3 kaggle/build_notebook.py
"""

import json
from pathlib import Path

HERE = Path(__file__).resolve().parent
OUT = HERE / "animate_stickers.ipynb"

# Public (link-only) zip of the 7 x 512px sticker inputs, uploaded to the
# 02-ExpandedPNG10 Drive folder.  Regenerate with the upload + make_public calls;
# the notebook downloads it with gdown, no login needed.
INPUTS_ZIP_ID = "1Wflb46vkXCUQQUiFfxDNwAn8oh8bpDiR"

MD_HEAD = """# 贴纸 AI 动效（Kaggle GPU 版）

把 7 张情侣贴纸 PNG 用 AnimateDiff v2 做成真·AI 动画（图生视频），输出 mp4 + GIF。
和台式机 `deploy_video.py` 的 `animate` 是同一套配方（SD1.5 + AnimateDiff v2 +
ft-MSE VAE，VAE 编码→加噪→联合去噪），只是跑在 Kaggle 免费 GPU 上。

## 开跑前 3 个开关（缺一不可）

1. 右侧 **Settings → Accelerator → GPU T4 x2**（免费，约 30 小时/周，以 Kaggle 页面为准）。
   ⚠️ **不要选 TPU**：AnimateDiff/diffusers 是 CUDA 代码，TPU 跑不了。
2. **Internet → ON**（要 pip 装包 + 从 HuggingFace 下模型，约 4 GB）。
3. 账号需**手机验证**，否则 GPU 选项是灰的。

然后 **Run All**，全部跑完约 25–40 分钟。跑完后：
- 结果在 `./sticker_gifs_ai/`（每张贴纸 1 个 mp4 + 1 个 GIF），也会打成
  `/kaggle/working/sticker_gifs_ai.zip`，在右侧 Output 里下载。
- **跑完务必 Stop session**（左下 Active Events），开着也烧每周额度。
"""

CODE_ENV = """import shutil, subprocess
print("=== nvidia-smi ===")
print(shutil.which("nvidia-smi") and subprocess.run(
    ["nvidia-smi", "--query-gpu=name,memory.total", "--format=csv"],
    capture_output=True, text=True).stdout or "NO GPU - stop here and pick GPU T4 x2")
import torch
print("torch:", torch.__version__, "| cuda:", torch.cuda.is_available(),
      "| device:", torch.cuda.get_device_name(0) if torch.cuda.is_available() else "-")
assert torch.cuda.is_available(), "no CUDA - set Accelerator to GPU T4 x2 and re-run"
"""

CODE_INSTALL = """# Kaggle 自带 torch；补 diffusers 全家桶 + 下载/编码工具（Internet 必须 ON）
!pip install -q diffusers transformers accelerate imageio imageio-ffmpeg gdown pillow
import diffusers, transformers
print("diffusers", diffusers.__version__, "| transformers", transformers.__version__)
"""

CODE_INPUTS = '''"""Download the 7 sticker inputs (512px, white background)."""
import os, zipfile

ZIP_ID = "''' + INPUTS_ZIP_ID + '''"
os.makedirs("inputs", exist_ok=True)
if not [f for f in os.listdir("inputs") if f.endswith(".png")]:
    url = f"https://drive.google.com/uc?export=download&id={ZIP_ID}"
    print("downloading", url)
    import gdown
    gdown.download(url, "inputs.zip", quiet=False)
    with zipfile.ZipFile("inputs.zip") as z:
        z.extractall("inputs")
    os.remove("inputs.zip")
files = sorted(f for f in os.listdir("inputs") if f.endswith(".png"))
print(f"{len(files)} inputs:", files)
assert len(files) == 7, "expected 7 sticker PNGs"
'''

CODE_PROMPTS = '''"""One prompt per sticker: describe the motion, keep the character."""
from PIL import Image

PROMPTS = {
    "s11_hug.png":      "cute anime couple sticker, girl hugging boy's arm affectionately, gentle sway, subtle loopable motion, vibrant, clean lines",
    "s12_shoulder.png": "cute anime couple sticker, leaning shoulder to shoulder tenderly, soft breathing motion, hair swaying lightly, subtle loopable motion, vibrant, clean lines",
    "s13_cheeks.png":   "cute anime couple sticker, holding each other's cheeks lovingly, gentle caress motion, subtle loopable motion, vibrant, clean lines",
    "s15_bangs.png":    "cute anime couple sticker, tenderly fixing hair bangs, fingertip brushing motion, subtle loopable motion, vibrant, clean lines",
    "s16_pinky.png":    "cute anime couple sticker, pinky promise fingers linked, slight pressing motion, subtle loopable motion, vibrant, clean lines",
    "s17_palms.png":    "cute anime couple sticker, two characters with palms pressed together, gentle bounce and sway, subtle loopable motion, vibrant, clean lines",
    "s18_fistbump.png": "cute anime couple sticker, fist bump of tacit understanding, light bumping motion, subtle loopable motion, vibrant, clean lines",
}
NEGATIVE = "deformed, blurry, extra fingers, mutated hands, fused faces, watermark, text, low quality"

# sanity: show the inputs at a glance
thumbs = []
for name in sorted(PROMPTS):
    im = Image.open(f"inputs/{name}").convert("RGB")
    im.thumbnail((160, 160))
    thumbs.append(im)
sheet = Image.new("RGB", (160 * len(thumbs), 160), "white")
for i, t in enumerate(thumbs):
    sheet.paste(t, (i * 160, (160 - t.height) // 2))
sheet.save("inputs_sheet.jpg")
from IPython.display import Image as Show
Show("inputs_sheet.jpg")
'''

CODE_MODEL = '''"""Load SD1.5 + AnimateDiff v2 motion adapter + ft-MSE VAE (~4 GB download)."""
import torch
from diffusers import (AnimateDiffPipeline, AutoencoderKL, DDIMScheduler,
                       MotionAdapter, StableDiffusionPipeline)

DTYPE = torch.float16
print("loading SD1.5 ...")
base = StableDiffusionPipeline.from_pretrained(
    "runwayml/stable-diffusion-v1-5", torch_dtype=DTYPE)
print("loading AnimateDiff v2 motion adapter ...")
adapter = MotionAdapter.from_pretrained(
    "guoyww/animatediff-motion-adapter-v1-5-2", torch_dtype=DTYPE)
pipe = AnimateDiffPipeline.from_pipe(base, motion_adapter=adapter)
pipe.scheduler = DDIMScheduler.from_config(
    pipe.scheduler.config, beta_schedule="linear", clip_sample=False,
    timestep_spacing="linspace", steps_offset=1)
print("loading ft-MSE VAE ...")
pipe.vae = AutoencoderKL.from_pretrained("stabilityai/sd-vae-ft-mse",
                                         torch_dtype=DTYPE)
pipe.to("cuda")
pipe.enable_vae_slicing()
# the VAE encodes/decodes in fp32: fp16 latents overflow on flat cartoon
# fills and come back with neon blotches
pipe.vae.to(torch.float32)
print("ready on", torch.cuda.get_device_name(0))
'''

CODE_ANIMATE = '''"""Animate ONE still: VAE-encode -> noise to strength -> denoise jointly.

Same recipe as deploy_video.py IMAGE_RENDER_SCRIPT: the noise is a shared
component (keeps the character identical across frames) plus a small per-frame
jitter (lets the motion module move it).
"""
import time
import numpy as np
import torch
from diffusers.utils import export_to_video
from PIL import Image

@torch.no_grad()
def animate_still(path, prompt, out_prefix, frames=16, steps=20, size=512,
                  fps=8, seed=42, guidance=7.5, strength=0.6):
    started = time.time()
    device = pipe.device
    unet_dtype = pipe.unet.dtype
    init = Image.open(path).convert("RGB").resize((size, size), Image.LANCZOS)
    px = (torch.from_numpy(np.asarray(init)).float() / 127.5 - 1.0).permute(2, 0, 1)
    px = px.unsqueeze(0).to(device, torch.float32)
    init_latent = pipe.vae.encode(px).latent_dist.mode() * pipe.vae.config.scaling_factor
    latents = init_latent.unsqueeze(2).repeat(1, 1, frames, 1, 1).to(unet_dtype)

    strength = min(0.9, max(0.2, float(strength)))
    pipe.scheduler.set_timesteps(steps, device=device)
    timesteps = pipe.scheduler.timesteps
    start_idx = min(max(int(round((1.0 - strength) * steps)), 0), steps - 1)
    alpha = pipe.scheduler.alphas_cumprod[timesteps[start_idx]].to(device, unet_dtype)
    gen = torch.Generator(device="cuda").manual_seed(int(seed))
    shape = latents.shape
    shared = torch.randn((shape[0], shape[1], 1, shape[3], shape[4]),
                         generator=gen, device=device, dtype=unet_dtype)
    jitter = torch.randn(shape, generator=gen, device=device, dtype=unet_dtype)
    noise = shared * 0.82 + jitter * 0.18
    latents = latents * alpha.sqrt() + noise * (1.0 - alpha).sqrt()

    enc = pipe.encode_prompt(prompt, device, 1, True, negative_prompt=NEGATIVE)
    prompt_embeds = torch.cat([enc[1], enc[0]])
    for t in timesteps[start_idx:]:
        model_in = torch.cat([latents, latents])
        model_in = pipe.scheduler.scale_model_input(model_in, t)
        pred = pipe.unet(model_in, t, encoder_hidden_states=prompt_embeds,
                         return_dict=False)[0]
        n_uncond, n_text = pred.chunk(2)
        pred = n_uncond + guidance * (n_text - n_uncond)
        latents = pipe.scheduler.step(pred, t, latents, return_dict=False)[0]
    outs = []
    scale = pipe.vae.config.scaling_factor
    for i in range(frames):
        sample = pipe.vae.decode(latents[:, :, i].float() / scale).sample
        arr = ((sample.clamp(-1, 1) + 1) / 2 * 255).round().byte()
        outs.append(Image.fromarray(arr[0].cpu().permute(1, 2, 0).numpy()))
    mp4 = f"{out_prefix}.mp4"
    gif = f"{out_prefix}.gif"
    export_to_video(outs, mp4, fps=fps)
    outs[0].save(gif, save_all=True, append_images=outs[1:],
                 duration=int(1000 / fps), loop=0)
    peak = torch.cuda.max_memory_allocated() / 1024**3
    print(f"{path}: {frames}f/{steps}s in {time.time()-started:.0f}s, "
          f"peak {peak:.1f} GB -> {mp4}, {gif}")
    torch.cuda.empty_cache()
    return outs
'''

CODE_RUN = '''"""Render all 7 stickers, show the GIFs inline."""
import os
from IPython.display import Image as Show, display

os.makedirs("sticker_gifs_ai", exist_ok=True)
for name in sorted(PROMPTS):
    out = f"sticker_gifs_ai/{name[:-4]}_ai"
    if os.path.exists(out + ".gif"):
        print(f"skip {name} (already rendered)")
    else:
        animate_still(f"inputs/{name}", PROMPTS[name], out,
                      frames=16, steps=20, strength=0.6, seed=42)
    display(Show(out + ".gif"))
print("done - 7 stickers rendered")
'''

CODE_ZIP = '''"""Pack everything for one-click download from the Output panel."""
import shutil
shutil.make_archive("/kaggle/working/sticker_gifs_ai", "zip", ".", "sticker_gifs_ai")
print("download: /kaggle/working/sticker_gifs_ai.zip")
!ls -la /kaggle/working/sticker_gifs_ai.zip sticker_gifs_ai/
'''


def cell(cell_type, source):
    base = {"cell_type": cell_type, "metadata": {},
            "source": source.splitlines(keepends=True)}
    if cell_type == "code":
        base.update({"execution_count": None, "outputs": []})
    return base


def main():
    nb = {"nbformat": 4, "nbformat_minor": 5, "metadata": {
        "kernelspec": {"display_name": "Python 3", "language": "python",
                       "name": "python3"},
        "language_info": {"name": "python", "version": "3.10.0"}},
        "cells": [
            cell("markdown", MD_HEAD),
            cell("code", CODE_ENV),
            cell("code", CODE_INSTALL),
            cell("code", CODE_INPUTS),
            cell("code", CODE_PROMPTS),
            cell("code", CODE_MODEL),
            cell("code", CODE_ANIMATE),
            cell("code", CODE_RUN),
            cell("code", CODE_ZIP),
        ]}
    OUT.write_text(json.dumps(nb, ensure_ascii=False, indent=1) + "\n",
                   encoding="utf-8")
    print("wrote", OUT, OUT.stat().st_size, "bytes")


if __name__ == "__main__":
    main()
