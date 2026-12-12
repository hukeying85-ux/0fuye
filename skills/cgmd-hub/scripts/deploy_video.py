#!/usr/bin/env python3
"""Install a text-to-video stack on this box and render one test clip.

The ``animate`` action reuses the same weights for image-to-video: a still is
VAE-encoded, noised, and denoised jointly across frames, and the clip comes
back as mp4 and/or gif inside the receipt.

Why this shape:

* The desktop already holds SD 1.5 (4.27 GB), the AnimateDiff v2 motion module
  (1.68 GB) and the ft-MSE VAE (0.33 GB) - see ``deploy_models.py``.  AnimateDiff
  is the one video stack those three weights are *exactly* the inputs for, so the
  only new download is the CUDA build of PyTorch.
* PyTorch for Windows is CPU-only on PyPI; the CUDA wheels live on
  ``download.pytorch.org`` as single ~2.4 GB files.  On the link measured here a
  single connection dies after 1-13 MB, so the wheel is fetched by the same
  range-splitting, resumable downloader the checkpoints use, and pip is then
  pointed at the local file with ``--find-links``.
* ffmpeg is not installed on the box and installing it needs an administrator.
  ``imageio-ffmpeg`` ships a static ffmpeg binary inside its wheel, so the clip
  is encoded without touching the system.

Every stage keeps its work on disk and reports what is left, so a job that runs
out of budget says "waiting" rather than dying silently.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import deploy_models as models  # noqa: E402  (shared downloader, tested there)

SCHEMA = "cgmd.video.v1"
TORCH_INDEX = "https://download.pytorch.org/whl/cu121"
# tried in order: cu121 first because the box's driver is new enough for all of
# them, but pytorch retires a cuda line from time to time and the page for it
# then stops carrying this interpreter's wheels
TORCH_INDEX_PAGES = ["https://download.pytorch.org/whl/cu126/torch/",
                     "https://download.pytorch.org/whl/cu124/torch/",
                     TORCH_INDEX + "/torch/"]
# small, pure-python-ish wheels: pip handles these over a slow link with retries
PIP_INDEXES = [
    "https://pypi.org/simple",
    "https://mirrors.tuna.tsinghua.edu.cn/pypi/web/simple",
    "https://mirrors.aliyun.com/pypi/simple",
]
RUNTIME_PACKAGES = [
    "diffusers>=0.27",
    "transformers>=4.38",
    "accelerate>=0.26",
    "imageio>=2.31",
    "imageio-ffmpeg>=0.4.9",
    "safetensors>=0.4",
]


def version_tuple(text: Optional[str]) -> tuple:
    """'2.5.1+cu121' -> (2, 5, 1); unusable input -> ()."""
    if not text:
        return ()
    digits = re.match(r"(\d+(?:\.\d+)*)", str(text).strip())
    if not digits:
        return ()
    return tuple(int(part) for part in digits.group(1).split("."))


# Measured 2026-12-02: the newest diffusers refuses to build a MotionAdapter
# with torch < 2.6 ("MotionAdapter requires `torch>=2.6`"), and the cu121 wheel
# line stops at 2.5.1.  Rather than pull another 2.5 GB of CUDA wheel, pin
# diffusers to the last line that works with the torch this box has.
DIFFUSERS_NEEDS_TORCH = (2, 6, 0)
DIFFUSERS_FLOOR = "diffusers>=0.27"
DIFFUSERS_PINNED = "diffusers>=0.27,<0.33"
# Measured 2026-12-02, second half of the same clash: transformers 5.25 dropped
# the flax helpers diffusers 0.32 still imports, so the render died with
# "cannot import name 'FLAX_WEIGHTS_NAME' from 'transformers.utils'".
TRANSFORMERS_FLOOR = "transformers>=4.38"
TRANSFORMERS_PINNED = "transformers>=4.38,<5"


def _pinned(torch_version: Optional[str]) -> bool:
    torch_bits = version_tuple(torch_version)
    return bool(torch_bits) and torch_bits < DIFFUSERS_NEEDS_TORCH


def wanted_diffusers(torch_version: Optional[str]) -> str:
    return DIFFUSERS_PINNED if _pinned(torch_version) else DIFFUSERS_FLOOR


def wanted_transformers(torch_version: Optional[str]) -> str:
    return TRANSFORMERS_PINNED if _pinned(torch_version) else TRANSFORMERS_FLOOR


def repair_specs(torch_version: Optional[str]) -> List[str]:
    """The pair to force when a render says the versions do not fit."""
    return [wanted_diffusers(torch_version), wanted_transformers(torch_version)]


def needs_repair(message: str) -> bool:
    """Render errors that mean "these package versions do not fit together"."""
    text = (message or "").lower()
    return ("requires `torch>=" in text or "requires torch>=" in text
            or "flax_weights_name" in text)


def needs_diffusers_downgrade(message: str) -> bool:      # older name, kept for callers
    return needs_repair(message)


class _KeptOldTorch(Exception):
    """Internal: the installed torch stays because no newer wheel exists."""


class VideoError(models.ModelsError):
    """A stage failed; the message is what the operator sees."""


# ---------------------------------------------------------------------------
# model files this box should already have
# ---------------------------------------------------------------------------
def model_paths(root: Path) -> Dict[str, Path]:
    return {
        "sd15-base": root / "ComfyUI" / "models" / "checkpoints" / "v1-5-pruned-emaonly.safetensors",
        "animatediff-v2": root / "ComfyUI" / "models" / "animatediff_models" / "mm_sd_v15_v2.ckpt",
        "vae-840000": root / "ComfyUI" / "models" / "vae" / "vae-ft-mse-840000-ema-pruned.safetensors",
    }


# ---------------------------------------------------------------------------
# torch wheel discovery
# ---------------------------------------------------------------------------
WHEEL_RE = re.compile(
    # the hash fragment is part of every href on a PyPI-style page; without it
    # the pattern silently finds nothing and the job reports "no wheel"
    r'href="[^"]*?(torch-(\d+(?:\.\d+)*)(?:%2B|\+)(cu\d+)-cp(\d+)-cp\d+-(win_amd64|linux_x86_64)\.whl)(?:#[^"]*)?"',
    re.IGNORECASE)


def _version_key(text: str) -> tuple:
    return tuple(int(part) for part in text.split("."))


def pick_wheel(html: str, python_tag: str = "312", platform_tag: str = "win_amd64",
               cuda_tag: str = "cu121", base: str = TORCH_INDEX) -> Optional[Dict[str, str]]:
    """Choose the newest CUDA torch wheel that this interpreter can install.

    The index page is plain HTML; picking the highest version rather than the
    first link is what keeps the choice stable when the page grows a nightly.
    """
    best = None
    for match in WHEEL_RE.finditer(html):
        href, version, cuda, py_tag, platform = match.group(1), match.group(2), \
            match.group(3), match.group(4), match.group(5)
        if py_tag != python_tag or platform != platform_tag:
            continue
        if cuda_tag and cuda.lower() != cuda_tag:
            continue
        if "rc" in version.lower():       # release candidates are not what a
            continue                       # zero-touch box should install
        # (note: testing the *filename* instead would match "to[rc]h")
        # the href is relative to the page it came from: cu126's page under the
        # cu121 prefix would 403 and leave a zero-byte "wheel" behind
        candidate = {"url": href if href.startswith("http") else base + "/" + href.lstrip("./"),
                     "version": version, "cuda": cuda, "python_tag": py_tag,
                     "platform": platform}
        if best is None or _version_key(version) > _version_key(best["version"]):
            best = candidate
    return best


def find_torch_wheel(log=None) -> Dict[str, str]:
    errors = []
    seen = []
    best: Optional[Dict[str, str]] = None
    for page in TORCH_INDEX_PAGES:
        info = models.probe(page)
        if not info.get("status") or info["status"] >= 400:
            errors.append("%s -> %s" % (page, info.get("status")))
            continue
        try:
            import urllib.request
            with urllib.request.urlopen(page, timeout=30) as response:
                html = response.read().decode("utf-8", "replace")
        except Exception as exc:                      # noqa: BLE001 - report, never crash
            errors.append("%s -> %s" % (page, exc))
            continue
        py_tag = "%d%d" % sys.version_info[:2]
        platform_tag = "win_amd64" if os.name == "nt" else "linux_x86_64"
        base = page.rsplit("/torch/", 1)[0]
        wheel = pick_wheel(html, python_tag=py_tag, platform_tag=platform_tag,
                           cuda_tag="", base=base)
        if wheel:
            if log:
                log("torch: %s (%s) on the index" % (wheel["version"], wheel["cuda"]))
            if best is None or version_tuple(wheel["version"]) > version_tuple(best["version"]):
                best = wheel
        anchors = len(re.findall(r'href="', html))
        sample = [match.group(1) for match in WHEEL_RE.finditer(html)][:1]
        seen.append({"page": page, "bytes": len(html), "hrefs": anchors,
                     "first_wheel": sample[0] if sample else "",
                     "wanted": "torch-*-cp%s-cp%s-*.whl" % (py_tag, py_tag)})
        errors.append("%s -> no cp%s %s wheel (%d hrefs, %d bytes)"
                      % (page, py_tag, platform_tag, anchors, len(html)))
    if best:
        return best
    raise VideoError("no CUDA torch wheel found: " + "; ".join(errors)
                     + " | pages: " + json.dumps(seen))


# ---------------------------------------------------------------------------
# small helpers
# ---------------------------------------------------------------------------
def _run(command: List[str], timeout: int = 1800, log=None) -> Dict[str, Any]:
    if log:
        log("+ " + " ".join(command))
    started = time.time()
    try:
        done = subprocess.run(command, capture_output=True, text=True, timeout=timeout,
                              errors="replace")
        code, out, err = done.returncode, done.stdout or "", done.stderr or ""
    except (OSError, subprocess.SubprocessError) as exc:
        code, out, err = 1, "", str(exc)
    tail = (out.strip().splitlines() or [""])[-3:]
    if log and code != 0:
        log("  exit %s: %s" % (code, (err.strip().splitlines() or [""])[-1][:200]))
    lines = err.strip().splitlines() or [""]
    return {"command": command, "exit_code": code, "seconds": round(time.time() - started, 1),
            "stdout_tail": tail, "stderr_tail": lines[-24:]}


def have_module(name: str) -> bool:
    return importlib.util.find_spec(name) is not None


def module_version(name: str) -> Optional[str]:
    try:
        from importlib.metadata import version
        return version(name)
    except Exception:                                  # noqa: BLE001
        return None


def ffmpeg_path(log=None) -> Optional[str]:
    """A static ffmpeg: the system one first, then the one imageio-ffmpeg ships."""
    found = shutil.which("ffmpeg")
    if found:
        return found
    try:
        import imageio_ffmpeg
        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:                                  # noqa: BLE001
        return None


def unet_motion_api() -> Dict[str, Any]:
    """Report the installed AnimateDiff UNet signature without loading weights."""
    try:
        import inspect
        from diffusers.models.unets.unet_motion_model import UNetMotionModel
        parameters = list(inspect.signature(UNetMotionModel.forward).parameters)
        return {"class": "UNetMotionModel", "forward_parameters": parameters,
                "accepts_num_frames": "num_frames" in parameters}
    except Exception as exc:                           # noqa: BLE001 - survey is read-only
        return {"error": "%s: %s" % (type(exc).__name__, str(exc)[:240])}


def gpu_info() -> Dict[str, Any]:
    report: Dict[str, Any] = {"nvidia_smi": None, "devices": [], "torch": None}
    exe = shutil.which("nvidia-smi")
    if exe:
        try:
            done = subprocess.run([exe, "--query-gpu=name,driver_version,memory.total",
                                   "--format=csv,noheader"], capture_output=True,
                                  text=True, timeout=30, errors="replace")
            if done.returncode == 0:
                for line in done.stdout.strip().splitlines():
                    parts = [part.strip() for part in line.split(",")]
                    if parts and parts[0]:
                        report["devices"].append({"name": parts[0],
                                                  "driver": parts[1] if len(parts) > 1 else "",
                                                  "memory": parts[2] if len(parts) > 2 else ""})
                report["nvidia_smi"] = exe
        except (OSError, subprocess.SubprocessError):
            report["nvidia_smi"] = None
    if have_module("torch"):
        probe_script = ("import json,torch;"
                        "print(json.dumps({'version':torch.__version__,"
                        "'cuda':torch.cuda.is_available(),"
                        "'device':(torch.cuda.get_device_name(0) if torch.cuda.is_available() else ''),"
                        "'cuda_version':torch.version.cuda}))")
        info = _run([sys.executable, "-c", probe_script], timeout=180)
        if info["exit_code"] == 0 and info["stdout_tail"]:
            try:
                report["torch"] = json.loads(info["stdout_tail"][-1])
            except ValueError:
                report["torch"] = None
    return report


# ---------------------------------------------------------------------------
# stages
# ---------------------------------------------------------------------------
def survey(root: Path, work: Path) -> Dict[str, Any]:
    files = {}
    for name, path in model_paths(root).items():
        files[name] = {"path": str(path), "exists": path.exists(),
                       "bytes": path.stat().st_size if path.exists() else 0}
    report = {
        "schema": SCHEMA, "action": "survey", "root": str(root), "work": str(work),
        "python": sys.version.split()[0], "executable": sys.executable,
        "platform": sys.platform, "pip": have_module("pip"),
        "packages": {name: module_version(name) for name in
                     ("torch", "diffusers", "transformers", "accelerate",
                      "imageio", "imageio-ffmpeg", "safetensors")},
        "unet_motion_api": unet_motion_api(),
        "ffmpeg": ffmpeg_path(), "models": files,
        "free_bytes": models.free_bytes(work), "free_human": models.human(models.free_bytes(work)),
        "time": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
    }
    report.update(gpu_info())
    named = [device["name"] for device in report["devices"]]
    report["gpu"] = named[0] if named else ""
    report["can_render"] = bool((report["torch"] or {}).get("cuda"))
    report["summary"] = ("survey: %s, torch %s cuda=%s, ffmpeg %s, models %d/3, %s free"
                         % (report["gpu"] or "no nvidia-smi",
                            (report["torch"] or {}).get("version", "absent"),
                            (report["torch"] or {}).get("cuda", False),
                            "yes" if report["ffmpeg"] else "no",
                            sum(1 for item in files.values() if item["exists"]),
                            report["free_human"]))
    return report


def _ensure_torch(work: Path, wheels: Path, soft: Optional[float], threads: int,
                  log=None) -> Dict[str, Any]:
    """The CUDA build of torch, fetched by ranges and resumed across runs.

    An installed torch below 2.6 is upgraded rather than pinned around: the
    modern diffusers/transformers pair needs it, and pinning both of them back
    was measured to fail twice (torch.accelerator, FLAX_WEIGHTS_NAME).
    """
    item: Dict[str, Any] = {"name": "torch-cuda"}
    info = gpu_info().get("torch") or {}
    installed = info.get("version") or module_version("torch")
    has_cuda = bool(info.get("cuda"))
    needs_newer = bool(installed) and version_tuple(installed) < DIFFUSERS_NEEDS_TORCH
    if installed and has_cuda and not needs_newer:
        item.update(status="present", version=installed)
        return item
    try:
        wheel = find_torch_wheel(log=log)
    except VideoError as exc:
        item.update(status="failed", errors=[str(exc)])
        return item
    if installed and has_cuda and version_tuple(wheel["version"]) < DIFFUSERS_NEEDS_TORCH:
        item.update(status="present", version=installed,
                    upgrade_skipped="no wheel above %s"
                    % ".".join(str(bit) for bit in DIFFUSERS_NEEDS_TORCH))
        return item
    if installed:
        item["upgrade_from"] = installed
    item["wheel"] = wheel["url"]
    target = wheels / wheel["url"].rsplit("/", 1)[-1].replace("%2B", "+")
    head = models.probe(wheel["url"])
    item["probe"] = head
    total = head.get("length") or 0
    if not head.get("status") or head["status"] >= 400 or not total:
        item.update(status="failed", errors=["%s -> HTTP %s (no length)"
                                             % (wheel["url"], head.get("status"))])
        return item
    if not target.exists() or target.stat().st_size != total:
        if soft and time.time() > soft:
            item.update(status="deferred", missing_bytes=total, written_bytes=0,
                        reason="budget reached before the wheel started")
            return item
        try:
            models.parallel_download(wheel["url"], target, total, threads=threads,
                                     log=log, deadline=soft)
        except models.PartialDownload as exc:
            item.update(status="deferred", written_bytes=exc.written,
                        missing_bytes=exc.missing,
                        reason="the wheel resumes on the next run")
            return item
    if target.stat().st_size != total:
        item.update(status="deferred", written_bytes=target.stat().st_size,
                    missing_bytes=max(0, total - target.stat().st_size),
                    reason="the wheel resumes on the next run")
        return item
    spec = "torch==" + wheel["version"] + "+" + wheel["cuda"]
    attempts = []
    run = {"exit_code": 1, "seconds": 0.0, "stdout_tail": [], "stderr_tail": []}
    for index in PIP_INDEXES + [""]:
        command = [sys.executable, "-m", "pip", "install", "--no-input",
                   "--disable-pip-version-check", "--find-links", str(wheels)]
        if index:
            command += ["--index-url", index]
        command.append(spec)
        run = _run(command, timeout=int(max(300, (soft - time.time()) if soft else 1800)),
                   log=log)
        attempts.append({"index": index or "(configured)", "exit_code": run["exit_code"]})
        if run["exit_code"] == 0:
            item["index"] = index or "(configured)"
            break
    item["attempts"] = attempts
    item.update(status="downloaded" if run["exit_code"] == 0 else "failed",
                bytes=total, version=wheel["version"] + "+" + wheel["cuda"])
    item.update({key: run[key] for key in ("exit_code", "seconds", "stdout_tail")})
    if item["status"] == "failed":
        item["errors"] = ["; ".join(run["stderr_tail"][-2:])]
    return item


def _ensure_runtime(missing: List[str], soft: Optional[float], log=None) -> Dict[str, Any]:
    """The small pure-python stack, through whichever index actually answers."""
    item: Dict[str, Any] = {"name": "runtime-packages", "wanted": missing}
    if not missing:
        item["status"] = "present"
        return item
    if soft and time.time() > soft:
        item.update(status="deferred", reason="job budget reached before pip could run")
        return item
    attempts = []
    budget = int(max(150, (soft - time.time()) if soft else 1200))
    for index in PIP_INDEXES + [""]:
        command = [sys.executable, "-m", "pip", "install", "--no-input",
                   "--disable-pip-version-check", "--retries", "20", "--timeout", "60"]
        if index:
            command += ["--index-url", index]
        command += missing
        run = _run(command, timeout=budget, log=log)
        attempts.append({"index": index or "(configured)", "exit_code": run["exit_code"],
                         "stderr_tail": run["stderr_tail"]})
        if run["exit_code"] == 0:
            item.update({key: run[key] for key in ("exit_code", "seconds",
                                                   "stdout_tail", "stderr_tail")})
            item["index"] = index or "(configured)"
            break
    item["attempts"] = attempts
    item["status"] = "downloaded" if any(a["exit_code"] == 0 for a in attempts) else "failed"
    if item["status"] == "failed":
        item.setdefault("exit_code", 1)
    return item


def install(work: Path, deadline_seconds: float = 0, threads: int = 6, log=None,
            extra_specs: Optional[List[str]] = None) -> Dict[str, Any]:
    started = time.time()
    soft = (started + deadline_seconds - 45) if deadline_seconds else None
    work.mkdir(parents=True, exist_ok=True)
    wheels = work / "wheels"
    wheels.mkdir(parents=True, exist_ok=True)
    items: List[Dict[str, Any]] = []

    # torch first: every other version decision follows from which torch is here
    torch_item = _ensure_torch(work, wheels, soft, threads, log=log)
    items.append(torch_item)
    torch_version = module_version("torch") or torch_item.get("version")

    missing: List[str] = []
    for spec in RUNTIME_PACKAGES:
        name = spec.split(">")[0].split("=")[0]
        installed = module_version(name)
        if not installed:
            if name == "diffusers":
                missing.append(wanted_diffusers(torch_version))
            elif name == "transformers":
                missing.append(wanted_transformers(torch_version))
            else:
                missing.append(spec)
        elif name == "diffusers":
            if (wanted_diffusers(torch_version) == DIFFUSERS_PINNED
                    and version_tuple(installed) >= (0, 33)):
                missing.append(DIFFUSERS_PINNED)
        elif name == "transformers":
            if (wanted_transformers(torch_version) == TRANSFORMERS_PINNED
                    and version_tuple(installed) >= (5,)):
                missing.append(TRANSFORMERS_PINNED)
    for spec in (extra_specs or []):
        if spec not in missing:
            missing.append(spec)
    items.append(_ensure_runtime(missing, soft, log=log))

    ok = all(entry["status"] in ("present", "downloaded", "deferred") for entry in items)
    return {"schema": SCHEMA, "action": "install", "work": str(work), "ok": ok,
            "deferred": [entry["name"] for entry in items if entry["status"] == "deferred"],
            "items": items, "torch_version": torch_version,
            "seconds": round(time.time() - started, 1),
            "time": time.strftime("%Y-%m-%dT%H:%M:%S%z")}


# The same weights the publisher ships as a .ckpt, in diffusers layout.  Only
# fetched when the single-file loader cannot read that pickle.
ADAPTER_REPO = "https://huggingface.co/guoyww/animatediff-motion-adapter-v1-5-2/resolve/main"
ADAPTER_FILES = [("config.json", 800),
                 ("diffusion_pytorch_model.safetensors", 1_700_000_000)]


def resolve_under(root: Path, *parts: str) -> Path:
    path = Path(root)
    for part in parts:
        path = path / part
    return path


def adapter_dir(root: Path) -> Path:
    return resolve_under(root, "AnimateDiff", "motion-adapter-v1-5-2")


def adapter_ready(root: Path) -> bool:
    target = adapter_dir(root)
    return (target / "diffusion_pytorch_model.safetensors").exists() and \
        (target / "config.json").exists()


def ensure_adapter_dir(root: Path, threads: int = 6, deadline: Optional[float] = None,
                       log=None) -> Path:
    """Fetch the diffusers-format motion adapter, resuming across runs."""
    target = adapter_dir(root)
    target.mkdir(parents=True, exist_ok=True)
    for name, expected in ADAPTER_FILES:
        dest = target / name
        if dest.exists() and dest.stat().st_size > 0:
            continue
        head = models.probe(ADAPTER_REPO + "/" + name)
        if not head.get("status") or head["status"] >= 400:
            raise VideoError("%s/%s -> HTTP %s" % (ADAPTER_REPO, name, head.get("status")))
        total = head.get("length") or expected
        if total >= 64 * 1024 * 1024:
            models.parallel_download(ADAPTER_REPO + "/" + name, dest, total,
                                     threads=threads, log=log, deadline=deadline)
        else:
            models.download(ADAPTER_REPO + "/" + name, dest, 1, log=log, expected=total)
    return target


RENDER_SCRIPT = r'''
import json, sys, time, traceback
import torch
from diffusers import AnimateDiffPipeline, DDIMScheduler, MotionAdapter, StableDiffusionPipeline
from diffusers.utils import export_to_video

args = json.loads(sys.argv[1])
started = time.time()
# Two ways to the same 1.68 GB of motion weights: the publisher's pickled .ckpt
# through diffusers' single-file loader, or a diffusers-format copy when that
# loader cannot read the pickle ("Unable to load weights from checkpoint file").
if args.get("adapter_dir"):
    adapter = MotionAdapter.from_pretrained(args["adapter_dir"], torch_dtype=torch.float16)
else:
    try:
        adapter = MotionAdapter.from_single_file(args["motion"], torch_dtype=torch.float16)
    except Exception:
        print(json.dumps({"stage": "adapter", "error": traceback.format_exc()[-1500:]}))
        raise
base = StableDiffusionPipeline.from_single_file(args["checkpoint"], torch_dtype=torch.float16,
                                               use_safetensors=True)
pipe = AnimateDiffPipeline.from_pipe(base, motion_adapter=adapter)
pipe.scheduler = DDIMScheduler.from_config(
    pipe.scheduler.config, beta_schedule="linear", clip_sample=False,
    timestep_spacing="linspace", steps_offset=1)
if args.get("vae"):
    from diffusers import AutoencoderKL
    pipe.vae = AutoencoderKL.from_single_file(args["vae"], torch_dtype=torch.float16)
pipe.to("cuda")
pipe.enable_vae_slicing()
generator = torch.Generator(device="cuda").manual_seed(int(args["seed"]))
result = pipe(prompt=args["prompt"], negative_prompt=args.get("negative", ""),
              num_frames=int(args["frames"]), guidance_scale=float(args["guidance"]),
              num_inference_steps=int(args["steps"]), height=int(args["size"]),
              width=int(args["size"]), generator=generator)
frames = result.frames[0]
export_to_video(frames, args["mp4"], fps=int(args["fps"]))
peak = torch.cuda.max_memory_allocated() / (1024.0 ** 3)
print(json.dumps({"frames": len(frames), "seconds": round(time.time() - started, 1),
                  "peak_vram_gb": round(peak, 2),
                  "device": torch.cuda.get_device_name(0)}))
'''


IMAGE_RENDER_SCRIPT = r'''
import json, sys, time, traceback
import numpy as np
import torch
from diffusers import AnimateDiffPipeline, DDIMScheduler, MotionAdapter, StableDiffusionPipeline
from diffusers.utils import export_to_video
from PIL import Image

args = json.loads(sys.argv[1])
started = time.time()
if args.get("adapter_dir"):
    adapter = MotionAdapter.from_pretrained(args["adapter_dir"], torch_dtype=torch.float16)
else:
    try:
        adapter = MotionAdapter.from_single_file(args["motion"], torch_dtype=torch.float16)
    except Exception:
        print(json.dumps({"stage": "adapter", "error": traceback.format_exc()[-1500:]}))
        raise
base = StableDiffusionPipeline.from_single_file(args["checkpoint"], torch_dtype=torch.float16,
                                               use_safetensors=True)
pipe = AnimateDiffPipeline.from_pipe(base, motion_adapter=adapter)
pipe.scheduler = DDIMScheduler.from_config(
    pipe.scheduler.config, beta_schedule="linear", clip_sample=False,
    timestep_spacing="linspace", steps_offset=1)
if args.get("vae"):
    from diffusers import AutoencoderKL
    pipe.vae = AutoencoderKL.from_single_file(args["vae"], torch_dtype=torch.float16)
pipe.to("cuda")
pipe.enable_vae_slicing()
device = pipe.device
unet_dtype = pipe.unet.dtype
# the VAE encodes and decodes in fp32: fp16 latents overflow on flat cartoon
# fills and come back with neon blotches
pipe.vae.to(torch.float32)

width = int(args.get("width", args["size"]))
height = int(args.get("height", args["size"]))
init = Image.open(args["image"]).convert("RGB").resize((width, height), Image.LANCZOS)
px = (torch.from_numpy(np.asarray(init)).float() / 127.5 - 1.0).permute(2, 0, 1)
px = px.unsqueeze(0).to(device, torch.float32)
with torch.no_grad():
    init_latent = pipe.vae.encode(px).latent_dist.mode() * pipe.vae.config.scaling_factor
frames_n = int(args["frames"])
latents = init_latent.unsqueeze(2).repeat(1, 1, frames_n, 1, 1).to(unet_dtype)

strength = min(0.9, max(0.2, float(args.get("strength", 0.65))))
steps = int(args["steps"])
pipe.scheduler.set_timesteps(steps, device=device)
timesteps = pipe.scheduler.timesteps
start_idx = min(max(int(round((1.0 - strength) * steps)), 0), steps - 1)
t0 = timesteps[start_idx]
alpha = pipe.scheduler.alphas_cumprod[t0].to(device, unet_dtype)
gen = torch.Generator(device="cuda").manual_seed(int(args["seed"]))
shape = latents.shape
shared = torch.randn((shape[0], shape[1], 1, shape[3], shape[4]),
                     generator=gen, device=device, dtype=unet_dtype)
jitter = torch.randn(shape, generator=gen, device=device, dtype=unet_dtype)
noise = shared * 0.82 + jitter * 0.18
latents = latents * alpha.sqrt() + noise * (1.0 - alpha).sqrt()

enc = pipe.encode_prompt(args["prompt"], device, 1, True,
                         negative_prompt=args.get("negative", ""))
prompt_embeds = torch.cat([enc[1], enc[0]])
guidance = float(args["guidance"])
with torch.no_grad():
    for t in timesteps[start_idx:]:
        model_in = torch.cat([latents, latents])
        model_in = pipe.scheduler.scale_model_input(model_in, t)
        # Diffusers' UNetMotionModel accepts the 5D [batch, channels, frames,
        # height, width] latent and infers frames from sample.shape[2]. It then
        # flattens frames internally and passes the count to temporal blocks.
        # Do not pass num_frames here: in the installed 0.32.2 API that is not
        # a forward argument, and the 5D input already carries the frame axis.
        pred = pipe.unet(model_in, t, encoder_hidden_states=prompt_embeds,
                         return_dict=False)[0]
        n_uncond, n_text = pred.chunk(2)
        pred = n_uncond + guidance * (n_text - n_uncond)
        latents = pipe.scheduler.step(pred, t, latents, return_dict=False)[0]
frames = []
scale = pipe.vae.config.scaling_factor
with torch.no_grad():
    for index in range(frames_n):
        sample = pipe.vae.decode(latents[:, :, index].float() / scale).sample
        arr = ((sample.clamp(-1, 1) + 1) / 2 * 255).round().byte()
        frames.append(Image.fromarray(arr[0].cpu().permute(1, 2, 0).numpy()))
if args.get("mp4"):
    export_to_video(frames, args["mp4"], fps=int(args["fps"]))
if args.get("gif"):
    frames[0].save(args["gif"], save_all=True, append_images=frames[1:],
                   duration=int(1000 / int(args["fps"])), loop=0)
peak = torch.cuda.max_memory_allocated() / (1024.0 ** 3)
print(json.dumps({"frames": len(frames), "seconds": round(time.time() - started, 1),
                  "peak_vram_gb": round(peak, 2), "width": width, "height": height,
                  "device": torch.cuda.get_device_name(0)}))
'''


def fit_image_dimensions(width: int, height: int, max_side: int) -> tuple:
    """Fit a still inside a square max-side box without changing its aspect ratio.

    AnimateDiff's UNet needs spatial dimensions divisible by eight. Rounding to
    the nearest latent multiple keeps the resize within about 1.5% of the source
    ratio while avoiding the old portrait-to-square distortion.
    """
    if width <= 0 or height <= 0 or max_side <= 0:
        raise ValueError("image dimensions and max_side must be positive")
    scale = min(1.0, float(max_side) / max(width, height))

    def aligned(value):
        return max(8, int(round(value / 8.0)) * 8)

    return aligned(width * scale), aligned(height * scale)


def image_dimensions(image: str, max_side: int) -> tuple:
    """Read a still's dimensions and return its aspect-preserving render size."""
    try:
        from PIL import Image
        with Image.open(image) as source:
            return fit_image_dimensions(source.width, source.height, max_side)
    except Exception as exc:
        raise VideoError("could not read image dimensions: %s" % exc)


def render(root: Path, outdir: Path, prompt: str, frames: int = 16, steps: int = 12,
           size: int = 512, fps: int = 8, seed: int = 42, guidance: float = 7.5,
           embed_max_bytes: int = 1200000, timeout: int = 1800, threads: int = 6,
           deadline: Optional[float] = None, log=None, image: Optional[str] = None,
           strength: float = 0.65, formats: str = "mp4",
           label: str = "render") -> Dict[str, Any]:
    """Run one AnimateDiff clip from the weights already on this box.

    With ``image`` set, the clip is animated *from* that still: the still is
    VAE-encoded, noised up to ``strength``, and denoised jointly across frames
    so the motion module moves the given character instead of inventing a new
    one.  No extra weights are needed beyond the t2v stack.
    """
    paths = model_paths(root)
    missing = [name for name, path in paths.items() if not path.exists()]
    if missing:
        raise VideoError("missing weights: " + ", ".join(missing)
                         + " (run the comic job's models action first)")
    torch_info = gpu_info().get("torch") or {}
    if not torch_info.get("cuda"):
        raise VideoError("torch is not installed with CUDA (run this job's install action)")
    if formats not in ("mp4", "gif", "both"):
        raise VideoError("formats must be mp4, gif or both")
    image_path = ""
    if image:
        candidate = Path(image)
        if not candidate.is_absolute():
            # the mailbox passes repo-relative sticker paths (stickers/...);
            # resolve them against the cwd as well as this checkout
            for base in (Path.cwd(), HERE.parents[2]):
                probe = base / candidate
                if probe.exists():
                    candidate = probe
                    break
        if not candidate.exists():
            raise VideoError("image not found: %s" % image)
        image_path = str(candidate)
        label = "animate"
    image_width = image_height = 0
    if image_path:
        image_width, image_height = image_dimensions(image_path, size)
    outdir.mkdir(parents=True, exist_ok=True)
    mp4 = outdir / "test-clip.mp4"
    gif = outdir / "test-clip.gif"
    mp4_wanted = (not image_path) or formats in ("mp4", "both")
    gif_wanted = bool(image_path) and formats in ("gif", "both")
    attempts = []

    def _made() -> bool:
        return ((not mp4_wanted or mp4.exists())
                and (not gif_wanted or gif.exists()))

    def once(adapter_dir: str, tag: str) -> Dict[str, Any]:
        payload = {"checkpoint": str(paths["sd15-base"]), "motion": str(paths["animatediff-v2"]),
                   "vae": str(paths["vae-840000"]) if paths["vae-840000"].exists() else "",
                   "adapter_dir": adapter_dir,
                   "prompt": prompt, "frames": frames, "steps": steps, "size": size,
                   "fps": fps, "seed": seed, "guidance": guidance,
                   "mp4": str(mp4) if mp4_wanted else "",
                   "gif": str(gif) if gif_wanted else "",
                   "image": image_path, "strength": strength,
                   "width": image_width or size, "height": image_height or size}
        script = IMAGE_RENDER_SCRIPT if image_path else RENDER_SCRIPT
        run = _run([sys.executable, "-c", script, json.dumps(payload)],
                   timeout=timeout, log=log)
        attempts.append({"adapter": tag, "exit_code": run["exit_code"],
                         "stderr_tail": run["stderr_tail"][-6:]})
        run["label"] = tag
        return run

    if adapter_ready(root):
        run = once(str(adapter_dir(root)), "diffusers-format")
    else:
        run = once("", "single-file")
    if run["exit_code"] != 0 and not mp4.exists():
        said = " ".join(run["stderr_tail"]).lower()
        if "unable to load weights" in said or "checkpoint file" in said:
            # the pickled .ckpt is unreadable by this diffusers; the same weights
            # exist in diffusers layout and that path is documented
            if log:
                log("the .ckpt would not load; fetching the diffusers-format adapter")
            fetched = ensure_adapter_dir(root, threads=threads, deadline=deadline, log=log)
            run = once(str(fetched), "diffusers-format")
    if run["exit_code"] != 0 or not _made():
        raise VideoError("%s failed (exit %s, %d attempt(s)): %s"
                         % (label, run["exit_code"], len(attempts),
                            " | ".join("; ".join(item["stderr_tail"][-3:]) for item in attempts)[-700:]))
    meta = {}
    try:
        meta = json.loads(run["stdout_tail"][-1])
    except (ValueError, IndexError):
        meta = {}
    receipt = {"schema": SCHEMA, "action": label, "ok": True,
               "prompt": prompt, "frames": meta.get("frames", frames),
               "fps": fps, "size": size, "steps": steps, "seed": seed,
               "seconds": meta.get("seconds"), "peak_vram_gb": meta.get("peak_vram_gb"),
               "device": meta.get("device"),
               "weights": {name: str(path) for name, path in paths.items()},
               "adapter": run.get("label", "single-file"),
               "attempts": [{"adapter": item["adapter"], "exit_code": item["exit_code"]}
                            for item in attempts],
               "time": time.strftime("%Y-%m-%dT%H:%M:%S%z")}
    if image_path:
        receipt["image"] = image_path
        receipt["strength"] = strength
        receipt["width"] = meta.get("width", image_width)
        receipt["height"] = meta.get("height", image_height)
    parts = []

    def _carry(path: Path, key: str, blob_key: str) -> None:
        blob = path.read_bytes()
        parts.append("%s %s" % (key, models.human(len(blob))))
        receipt[key + "_path" if key == "gif" else "path"] = str(path)
        if key == "mp4":
            receipt["bytes"] = len(blob)
            receipt["sha256"] = hashlib.sha256(blob).hexdigest()
        else:
            receipt["gif_bytes"] = len(blob)
            receipt["gif_sha256"] = hashlib.sha256(blob).hexdigest()
        if len(blob) <= embed_max_bytes:
            # the desk can only publish text; a small base64 copy rides along
            # in the receipt so the clip reaches the operator untouched
            receipt[blob_key] = base64.b64encode(blob).decode("ascii")
            receipt["embedded"] = True
        else:
            receipt.setdefault("embedded", False)
            receipt.setdefault("embed_note",
                               ("%s is %s, larger than the %s the receipt may carry"
                                % (key, models.human(len(blob)),
                                   models.human(embed_max_bytes))))

    receipt["embedded"] = False
    if mp4_wanted:
        _carry(mp4, "mp4", "mp4_base64")
    if gif_wanted and gif.exists():
        _carry(gif, "gif", "gif_base64")
    receipt["summary"] = ("%s: %s, %d frames, %.1fs, peak %.1f GB VRAM%s"
                          % (label, ", ".join(parts) or "no output", receipt["frames"],
                             receipt["seconds"] or 0, receipt["peak_vram_gb"] or 0,
                             "" if receipt["embedded"] else " (not embedded)"))
    return receipt


def render_with_repair(root: Path, outdir: Path, work: Path, prompt: str, log=None,
                       **options) -> Dict[str, Any]:
    """Render once; if diffusers is newer than this torch allows, pin and retry.

    Hard-coding the pin at install time covers today's versions, but the honest
    general rule is "believe the error": a render that fails with "requires
    `torch>=X`" is fixed by installing a diffusers that accepts what we have.
    """
    options = dict(options)
    threads = int(options.pop("threads", 6)) or 6   # install's knob, not render's
    try:
        return render(root, outdir, prompt, log=log, threads=threads, **options)
    except VideoError as exc:
        if not needs_diffusers_downgrade(str(exc)):
            raise
        if log:
            log("diffusers is newer than this torch; pinning %s and retrying" % DIFFUSERS_PINNED)
        repair = install(work, threads=threads, log=log,
                         extra_specs=repair_specs(module_version("torch")))
        if not repair.get("ok"):
            raise VideoError(str(exc) + " | the downgrade to " + DIFFUSERS_PINNED + " failed")
        return render(root, outdir, prompt, log=log, threads=threads, **options)


def summarise(receipt: Dict[str, Any]) -> str:
    action = receipt.get("action")
    if action == "survey":
        return receipt["summary"]
    if action == "install":
        waiting = receipt.get("deferred") or []
        text = "install: %d/%d step(s) ready" % (
            sum(1 for item in receipt["items"] if item["status"] in ("present", "downloaded")),
            len(receipt["items"]))
        if waiting:
            text += "; waiting for the next run: " + ", ".join(waiting)
        return text
    if action == "render":
        return receipt.get("summary", "render")
    return "video: %s" % action


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="install a t2v stack and render a clip")
    parser.add_argument("--action", default="auto",
                        choices=["auto", "survey", "install", "render", "animate"])
    parser.add_argument("--image", default="",
                        help="still to animate (repo-relative stickers/... or absolute)")
    parser.add_argument("--strength", type=float, default=0.65,
                        help="how far the still is noised before denoising (0.2-0.9)")
    parser.add_argument("--format", default="mp4", choices=["mp4", "gif", "both"],
                        help="clip container(s); animate usually wants both")
    parser.add_argument("--root", default="", help="model root (F:\\cgmd\\models)")
    parser.add_argument("--work", default="", help="scratch dir for wheels and renders")
    parser.add_argument("--out", default="", help="write the JSON receipt here")
    parser.add_argument("--prompt", default="a paper boat drifting down a rainy street, cinematic")
    parser.add_argument("--frames", type=int, default=16)
    parser.add_argument("--steps", type=int, default=12)
    parser.add_argument("--size", type=int, default=512)
    parser.add_argument("--fps", type=int, default=8)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--embed-max-bytes", type=int, default=1200000)
    parser.add_argument("--threads", type=int, default=6)
    parser.add_argument("--deadline-seconds", type=float, default=0)
    parser.add_argument("--quiet", action="store_true")
    args = parser.parse_args(argv)

    def log(message: str) -> None:
        if not args.quiet:
            sys.stderr.write(message + "\n")

    root = Path(args.root or (Path(os.environ.get("CGMD_MODELS", "F:/cgmd/models"))))
    work = Path(args.work or (Path(os.environ.get("CGMD_VIDEO", "F:/cgmd/video"))))
    receipt: Dict[str, Any] = {"schema": SCHEMA, "action": args.action, "root": str(root),
                               "work": str(work)}
    try:
        if args.action in ("auto", "survey"):
            receipt = survey(root, work)
        if args.action in ("auto", "install"):
            installed = install(work, deadline_seconds=args.deadline_seconds,
                                threads=args.threads, log=log)
            if args.action == "auto":
                receipt = {"schema": SCHEMA, "action": "auto", "root": str(root),
                           "work": str(work), "stages": [receipt, installed],
                           "deferred": installed.get("deferred", []),
                           "ok": installed.get("ok", False),
                           "summary": summarise(receipt) + " | " + summarise(installed)}
            else:
                receipt = installed
        if args.action == "auto" and receipt.get("ok"):
            outdir = work / ("render-" + time.strftime("%Y%m%d-%H%M%S"))
            try:
                clip = render_with_repair(root, outdir, work, args.prompt, log=log,
                                          frames=args.frames, steps=args.steps, size=args.size,
                                          fps=args.fps, seed=args.seed,
                                          embed_max_bytes=args.embed_max_bytes,
                                          threads=args.threads,
                                          deadline=(time.time() + args.deadline_seconds - 120)
                                          if args.deadline_seconds else None)
            except Exception as exc:                       # noqa: BLE001 - a crash must
                # still leave a receipt: the survey and install stages above are
                # expensive and worth reading even when the renderer dies badly
                receipt["ok"] = False
                receipt["error"] = "%s: %s" % (type(exc).__name__, exc)
                receipt["summary"] = (receipt["summary"] + " | render failed: "
                                      + receipt["error"][:300])
                if args.out:
                    Path(args.out).write_text(json.dumps(receipt, indent=1), encoding="utf-8")
                log(receipt["summary"])
                return 1
            receipt["stages"].append(clip)
            receipt["summary"] = receipt["summary"] + " | " + summarise(clip)
        if args.action == "render":
            receipt = render(root, work / ("render-" + time.strftime("%Y%m%d-%H%M%S")),
                             args.prompt, frames=args.frames, steps=args.steps, size=args.size,
                             fps=args.fps, seed=args.seed,
                             embed_max_bytes=args.embed_max_bytes, log=log)
        if args.action == "animate":
            if not args.image:
                raise VideoError("animate needs --image <sticker file>")
            torch_info = gpu_info().get("torch") or {}
            if not torch_info.get("cuda"):
                # a first animate on a fresh box: install the runtime now and
                # let the next run do the render, like install's deferred items
                receipt = install(work, deadline_seconds=args.deadline_seconds,
                                  threads=args.threads, log=log)
                receipt["note"] = "runtime installed; re-run animate to render"
            else:
                receipt = render(root, work / ("render-" + time.strftime("%Y%m%d-%H%M%S")),
                                 args.prompt, frames=args.frames, steps=args.steps,
                                 size=args.size, fps=args.fps, seed=args.seed,
                                 embed_max_bytes=args.embed_max_bytes, log=log,
                                 image=args.image, strength=args.strength,
                                 formats=args.format)
    except Exception as exc:                             # noqa: BLE001 - any crash
        # (a SyntaxError in a subprocess, an UnboundLocalError here) must leave a
        # receipt saying which stage died, not just a traceback in video.log
        error = str(exc) if isinstance(exc, (VideoError, models.ModelsError)) \
            else "%s: %s" % (type(exc).__name__, exc)
        receipt = {"schema": SCHEMA, "action": args.action, "ok": False,
                   "root": str(root), "work": str(work), "error": error,
                   "summary": "video %s -> fail: %s" % (args.action, error)}
        if args.out:
            Path(args.out).write_text(json.dumps(receipt, indent=1), encoding="utf-8")
        log(receipt["summary"])
        return 1
    receipt.setdefault("ok", True)
    receipt.setdefault("summary", summarise(receipt))
    text = json.dumps(receipt, indent=1)
    if args.out:
        Path(args.out).write_text(text, encoding="utf-8")
    else:
        sys.stdout.write(text + "\n")
    log(receipt["summary"])
    return 0 if receipt.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
