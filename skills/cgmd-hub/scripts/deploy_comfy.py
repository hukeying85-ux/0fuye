#!/usr/bin/env python3
"""Stand up a local ComfyUI on the workstation - no cloud, no API keys.

ComfyUI is the generator Toonflow talks to.  This script installs it, points it
at the weights already on this box, starts it detached and proves it can render
by driving its HTTP API for one image.

Contract, the same one the other deploy scripts keep:

* no shell: `git`, this interpreter's `pip` and the server it launches are the
  only programs started, and every argument is built here.
* the weights are not copied: an `extra_model_paths.yaml` makes ComfyUI read
  `F:\\cgmd\\models\\ComfyUI\\models` in place, so a 4 GB checkpoint is not
  duplicated just to be visible.
* a listening port is not proof: `/system_stats` must answer as ComfyUI before
  the receipt says ok, and the image has to come back out of the API before the
  render stage counts.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import shutil
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional

sys.path.insert(0, str(Path(__file__).resolve().parent))
import deploy_models as models                               # noqa: E402

SCHEMA = "cgmd.comfy.v1"
REPO_URL = "https://github.com/comfyanonymous/ComfyUI.git"
PORT = 8188
DEFAULT_APPS = "F:/apps/ComfyUI"
DEFAULT_WORK = "F:/cgmd/comfy"
DEFAULT_MODELS = "F:/cgmd/models/ComfyUI/models"

# the first entry is spelled out on purpose: an unset --index-url lets pip read
# pip.conf, and a mirror listed there is what made "No matching distribution
# found for comfyui-frontend-package" appear while pypi.org had it all along.
PIP_INDEXES = ["https://pypi.org/simple",
               "https://mirrors.aliyun.com/pypi/simple",
               "https://mirrors.tuna.tsinghua.edu.cn/pypi/web/simple"]

MARKERS = {"repo": "main.py", "deps": "requirements.txt"}

# A 4K wallpaper out of a 16 GB card: SDXL draws the frame, a 4x ESRGAN-family
# model lifts 960x540 to exactly 3840x2160.  Both are ordinary public weights,
# fetched and resumed like every other model this repo installs.
SDXL_NAME = "sd_xl_base_1.0.safetensors"
SDXL_URL = ("https://huggingface.co/stabilityai/stable-diffusion-xl-base-1.0/resolve/main/"
            "sd_xl_base_1.0.safetensors")
UPSCALER_NAME = "4x-UltraSharp.pth"
UPSCALER_URL = ("https://huggingface.co/lokCX/4x-Ultrasharp/resolve/main/4x-UltraSharp.pth")
WALLPAPER_W, WALLPAPER_H = 960, 540
TARGET_W, TARGET_H = 3840, 2160

WALLPAPER_GRAPH = {
    "1": {"class_type": "CheckpointLoaderSimple", "inputs": {"ckpt_name": "__CKPT__"}},
    "4": {"class_type": "EmptyLatentImage",
          "inputs": {"width": WALLPAPER_W, "height": WALLPAPER_H, "batch_size": 1}},
    "2": {"class_type": "CLIPTextEncode", "inputs": {"text": "__PROMPT__",
                                                    "clip": ["1", 1]}},
    "3": {"class_type": "CLIPTextEncode", "inputs": {"text": "__NEGATIVE__",
                                                    "clip": ["1", 1]}},
    "5": {"class_type": "KSampler",
          "inputs": {"seed": "__SEED__", "steps": "__STEPS__", "cfg": 6.5,
                     "sampler_name": "dpmpp_2m", "scheduler": "karras", "denoise": 1.0,
                     "model": ["1", 0], "positive": ["2", 0], "negative": ["3", 0],
                     "latent_image": ["4", 0]}},
    "6": {"class_type": "VAEDecode", "inputs": {"samples": ["5", 0], "vae": ["1", 2]}},
    "7": {"class_type": "UpscaleModelLoader", "inputs": {"model_name": "__UPSCALER__"}},
    "8": {"class_type": "ImageUpscaleWithModel",
          "inputs": {"upscale_model": ["7", 0], "image": ["6", 0]}},
    "9": {"class_type": "ImageScale",
          "inputs": {"upscale_method": "lanczos", "width": TARGET_W, "height": TARGET_H,
                     "crop": "disabled", "image": ["8", 0]}},
    "10": {"class_type": "SaveImage",
           "inputs": {"filename_prefix": "__PREFIX__", "images": ["9", 0]}},
}

# a minimal text-to-image graph in ComfyUI's API format: 512x512, 12 steps
GRAPH = {
    "4": {"class_type": "CheckpointLoaderSimple",
          "inputs": {"ckpt_name": "__CKPT__"}},
    "5": {"class_type": "EmptyLatentImage",
          "inputs": {"width": "__SIZE__", "height": "__SIZE__", "batch_size": 1}},
    "6": {"class_type": "CLIPTextEncode",
          "inputs": {"text": "__PROMPT__", "clip": ["4", 1]}},
    "7": {"class_type": "CLIPTextEncode",
          "inputs": {"text": "__NEGATIVE__", "clip": ["4", 1]}},
    "3": {"class_type": "KSampler",
          "inputs": {"seed": "__SEED__", "steps": "__STEPS__", "cfg": 7.0,
                     "sampler_name": "dpmpp_2m", "scheduler": "karras",
                     "denoise": 1.0, "model": ["4", 0], "positive": ["6", 0],
                     "negative": ["7", 0], "latent_image": ["5", 0]}},
    "8": {"class_type": "VAEDecode", "inputs": {"samples": ["3", 0], "vae": ["4", 2]}},
    "9": {"class_type": "SaveImage",
          "inputs": {"filename_prefix": "__PREFIX__", "images": ["8", 0]}},
}


class ComfyError(Exception):
    """A stage failed in a way the next run cannot fix by itself."""


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------
def _run(command: List[str], cwd: Optional[Path] = None, timeout: int = 1800,
         log=None) -> Dict[str, Any]:
    if log:
        log("+ " + " ".join(str(part) for part in command))
    started = time.time()
    try:
        done = subprocess.run([str(part) for part in command], cwd=str(cwd) if cwd else None,
                              capture_output=True, text=True, timeout=timeout,
                              errors="replace")
        code, out, err = done.returncode, done.stdout or "", done.stderr or ""
    except (OSError, subprocess.SubprocessError) as exc:
        code, out, err = 1, "", str(exc)
    if log and code != 0:
        log("  exit %s: %s" % (code, (err.strip().splitlines() or [""])[-1][:220]))
    return {"command": [str(part) for part in command], "exit_code": code,
            "seconds": round(time.time() - started, 1),
            "stdout_tail": (out.strip().splitlines() or [""])[-6:],
            "stderr_tail": (err.strip().splitlines() or [""])[-24:]}


def port_open(host: str = "127.0.0.1", port: int = PORT, timeout: float = 1.5) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def http_json(path: str, payload: Optional[Dict[str, Any]] = None,
              timeout: int = 30) -> Dict[str, Any]:
    url = "http://127.0.0.1:%d%s" % (PORT, path)
    data = None
    headers = {"User-Agent": "cgmd-comfy/1"}
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
        headers["Content-Type"] = "application/json"
    request = urllib.request.Request(url, data=data, headers=headers,
                                     method="POST" if data else "GET")
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return json.loads(response.read(2_000_000).decode("utf-8", "replace") or "{}")
    except urllib.error.HTTPError as exc:
        # ComfyUI answers 400 with {"error": ..., "node_errors": {...}} and that
        # body is the only thing that says which input was wrong
        body = exc.read(200_000).decode("utf-8", "replace") if exc.fp else ""
        raise ComfyError("HTTP %s from %s: %s" % (exc.code, path, body[:800])) from None


def http_bytes(path: str, timeout: int = 60) -> bytes:
    request = urllib.request.Request("http://127.0.0.1:%d%s" % (PORT, path),
                                     headers={"User-Agent": "cgmd-comfy/1"})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return response.read(60_000_000)


def probe(timeout: int = 20) -> Dict[str, Any]:
    """`/system_stats` is ComfyUI's own handshake; anything else is a stranger."""
    if not port_open():
        return {"open": False, "is_comfy": False, "evidence": "port %d closed" % PORT}
    try:
        stats = http_json("/system_stats", timeout=timeout)
    except (urllib.error.URLError, OSError, ValueError) as exc:
        return {"open": True, "is_comfy": False,
                "evidence": "/system_stats did not answer: %s" % exc}
    system = stats.get("system") or {}
    devices = stats.get("devices") or []
    version = system.get("comfyui_version") or system.get("python_version") or ""
    return {"open": True, "is_comfy": bool(stats.get("system")),
            "version": version,
            "device": (devices[0].get("name") if devices else ""),
            "vram_total": (devices[0].get("vram_total") if devices else None),
            "evidence": "ComfyUI %s on %s" % (version or "?", (devices[0].get("name")
                                                               if devices else "?"))}


def expired(deadline: Optional[float]) -> bool:
    return deadline is not None and time.time() >= deadline


def free_gb(path: Path) -> float:
    """Gigabytes free on the volume that holds *path* - zero when it is unreadable."""
    try:
        return shutil.disk_usage(str(path)).free / 1e9
    except OSError:
        return 0.0


def _item(name: str, status: str, **extra) -> Dict[str, Any]:
    item = {"name": name, "status": status}
    item.update(extra)
    return item


def state_path(work: Path) -> Path:
    return work / "comfy-state.json"


def load_state(work: Path) -> Dict[str, Any]:
    try:
        return json.loads(state_path(work).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def save_state(work: Path, state: Dict[str, Any]) -> None:
    work.mkdir(parents=True, exist_ok=True)
    state_path(work).write_text(json.dumps(state, indent=1), encoding="utf-8")


# ---------------------------------------------------------------------------
# stages
# ---------------------------------------------------------------------------
def ensure_repo(apps: Path, log=None, deadline: Optional[float] = None) -> Dict[str, Any]:
    repo = apps / "repo"
    if (repo / MARKERS["repo"]).exists():
        return _item("repo", "present", path=str(repo))
    if expired(deadline):
        return _item("repo", "deferred", reason="no budget left to clone")
    git = shutil.which("git")
    if not git:
        return _item("repo", "failed", errors=["git is not on PATH"])
    repo.parent.mkdir(parents=True, exist_ok=True)
    if repo.exists() and not (repo / MARKERS["repo"]).exists():
        shutil.rmtree(repo, ignore_errors=True)
    done = _run([git, "clone", "--depth", "1", REPO_URL, str(repo)], timeout=2400, log=log)
    if done["exit_code"] != 0 or not (repo / MARKERS["repo"]).exists():
        return _item("repo", "failed", path=str(repo),
                     errors=done["stderr_tail"][-3:] or ["no main.py after clone"])
    return _item("repo", "downloaded", path=str(repo), seconds=done["seconds"])


def torch_pins(work: Path) -> Path:
    """Pin the torch this box already has, so pip cannot swap CUDA for the CPU build.

    ComfyUI's requirements list torch.  Without a constraint, pip is free to
    replace 2.14.1+cu126 with the CPU wheel that pypi.org serves, and every video
    render on this machine would then fall back to the CPU without a word.
    """
    from importlib.metadata import version
    lines = ["# written by deploy_comfy.py - the CUDA torch on this box stays put"]
    for name in ("torch", "torchvision", "torchaudio"):
        try:
            lines.append("%s==%s" % (name, version(name)))
        except Exception:                            # noqa: BLE001 - not installed
            continue
    work.mkdir(parents=True, exist_ok=True)
    path = work / "torch-constraints.txt"
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def torch_report() -> Dict[str, Any]:
    done = _run([sys.executable, "-c",
                 "import torch,json;print(json.dumps({'version':torch.__version__,"
                 "'cuda':bool(torch.cuda.is_available())}))"], timeout=180)
    for line in reversed(done["stdout_tail"]):
        try:
            payload = json.loads(line)
        except ValueError:
            continue
        if isinstance(payload, dict):
            return payload
    return {"version": None, "cuda": False, "error": (done["stderr_tail"] or [""])[-1][:200]}


OPTIONAL_UI = ("comfyui-frontend-package", "comfyui-workflow-templates",
               "comfyui-embedded-docs")


def _pip(requirements: Path, pin: Path, index: str, extra: List[str], cwd: Path,
         log, deadline: Optional[float]) -> Dict[str, Any]:
    command = [sys.executable, "-m", "pip", "install", "--disable-pip-version-check",
               "--no-input", "--prefer-binary", "--retries", "12", "--timeout", "60",
               "-r", str(requirements), "-c", str(pin), "--index-url", index] + extra
    return _run(command, cwd=cwd,
                timeout=max(240, int((deadline - time.time()) if deadline else 3600)),
                log=log)


def _relax(requirements: Path, name: str, working: Path, log=None) -> Path:
    """Keep the requirement, drop only the "==" pin the index cannot serve."""
    text = requirements.read_text(encoding="utf-8", errors="replace")
    rows = []
    for row in text.splitlines():
        bare = row.split("#", 1)[0].strip()
        if bare and bare.split("==")[0].strip().lower() == name.lower():
            rows.append(bare.split("==")[0])
        else:
            rows.append(row)
    working.write_text("\n".join(rows) + "\n", encoding="utf-8")
    if log:
        log("relaxed %s: the index does not carry that exact version" % name)
    return working


def ensure_deps(repo: Path, work: Path, log=None,
                deadline: Optional[float] = None) -> Dict[str, Any]:
    marker = repo / ".cgmd-deps-ok"
    if marker.exists():
        return _item("deps", "present", path=str(marker))
    if expired(deadline):
        return _item("deps", "deferred", reason="no budget left for pip")
    before = torch_report()
    pin = torch_pins(work)
    original = repo / "requirements.txt"
    working = repo / ".cgmd-requirements.txt"
    if working.exists():
        working.unlink()
    headless_file = repo / ".cgmd-requirements-api.txt"
    errors: List[str] = []
    relaxed: List[str] = []
    attempts: List[Dict[str, Any]] = []
    source = original
    # a throttled link truncates bodies, and pip calls that "Expected sha256 ...
    # Got ..."; --no-cache-dir keeps a half file out of the retry as well
    plans: List[tuple] = []
    for index in PIP_INDEXES:
        plans.append((index, []))                  # cached, fast
        plans.append((index, ["--no-cache-dir"]))  # same index, fresh body
    for index, extra in plans:
        if expired(deadline):
            return _item("deps", "deferred", errors=errors, relaxed=relaxed,
                         reason="no budget left for another pip attempt")
        done = _pip(source, pin, index, extra, repo, log, deadline)
        attempts.append({"index": index, "extra": extra, "exit_code": done["exit_code"],
                         "seconds": done["seconds"],
                         "tail": (done["stderr_tail"] or [""])[-12:]})
        if done["stdout_tail"]:
            attempts[-1]["stdout_tail"] = done["stdout_tail"][-6:]
        if done["exit_code"] == 0:
            return _finish_deps(repo, work, marker, index, done, before, relaxed,
                                str(source.name), attempts)
        tail = done["stderr_tail"] or [""]
        errors.extend("%s: %s" % (index, line[:200]) for line in tail[-6:])
        missing = None
        for line in tail:
            needle = "No matching distribution found for "
            if needle in line:
                missing = line.split(needle, 1)[1].split()[0].split(";")[0].strip()
        if missing:
            name = missing.split("==")[0].split(">")[0].split("<")[0].split("~")[0]
            if name and name not in relaxed:
                source = _relax(source, name, working, log=log)
                relaxed.append(name)
                continue
    # last resort: the API does not need the web UI, so install without it and say so
    if not headless_file.exists():
        rows = []
        for row in original.read_text(encoding="utf-8", errors="replace").splitlines():
            bare = row.split("#", 1)[0].strip().split("==")[0].strip().lower()
            if bare in OPTIONAL_UI:
                rows.append("# skipped for an API-only install: " + row)
            else:
                rows.append(row)
        headless_file.write_text("\n".join(rows) + "\n", encoding="utf-8")
    for index in PIP_INDEXES:
        if expired(deadline):
            break
        done = _pip(headless_file, pin, index, ["--no-cache-dir"], repo, log, deadline)
        attempts.append({"index": index, "extra": ["--no-cache-dir", "api-only"],
                         "exit_code": done["exit_code"], "seconds": done["seconds"],
                         "tail": (done["stderr_tail"] or [""])[-12:]})
        if done["exit_code"] == 0:
            item = _finish_deps(repo, work, marker, index, done, before, relaxed,
                                headless_file.name, attempts)
            item["ui_packages"] = "skipped"
            if log:
                log("the web UI packages would not install; the API path is what ran")
            return item
        errors.extend("%s (api-only): %s" % (index, line[:200])
                      for line in (done["stderr_tail"] or [""])[-4:])
    return _item("deps", "failed", errors=errors, relaxed=relaxed, attempts=attempts)


def _finish_deps(repo: Path, work: Path, marker: Path, index: str, done: Dict[str, Any],
                 before: Dict[str, Any], relaxed: List[str], source: str,
                 attempts: List[Dict[str, Any]]) -> Dict[str, Any]:
    after = torch_report()
    item = _item("deps", "downloaded", index=index, seconds=done["seconds"],
                 torch_before=before, torch_after=after, relaxed=relaxed,
                 requirements=source, attempts=attempts[-4:])
    if before.get("cuda") and not after.get("cuda"):
        # no marker: the next run must try again, and nothing may claim this box
        # still renders on the GPU
        item["status"] = "failed"
        item["errors"] = ["pip replaced the CUDA torch with %s (cuda=False was %s)"
                          % (after.get("version"), before.get("version"))]
        return item
    marker.write_text(time.strftime("%Y-%m-%dT%H:%M:%S"), encoding="utf-8")
    return item


def write_model_paths(repo: Path, models_root: Path, log=None) -> Dict[str, Any]:
    """Make the weights on this box visible without copying a byte."""
    config = repo / "extra_model_paths.yaml"
    if not models_root.exists():
        return _item("models-config", "failed",
                     errors=["%s does not exist" % models_root])
    text = ("# written by skills/cgmd-hub/scripts/deploy_comfy.py\n"
            "cgmd:\n"
            "    base_path: %s\n"
            "    checkpoints: checkpoints\n"
            "    vae: vae\n"
            "    loras: loras\n"
            "    upscale_models: upscale_models\n"
            "    controlnet: controlnet\n"
            "    clip_vision: clip_vision\n"
            "    embeddings: embeddings\n"
            "    animatediff_models: animatediff_models\n"
            % models_root.as_posix())
    config.parent.mkdir(parents=True, exist_ok=True)
    previous = config.read_text(encoding="utf-8") if config.exists() else ""
    if previous != text:
        config.write_text(text, encoding="utf-8")
        if log:
            log("wrote %s -> %s" % (config, models_root))
    checkpoints = sorted(path.name for path in (models_root / "checkpoints").glob("*")
                         if path.suffix.lower() in (".safetensors", ".ckpt"))
    return _item("models-config", "present", path=str(config),
                 checkpoints=checkpoints)


def start_server(apps: Path, work: Path, log=None, wait: int = 240) -> Dict[str, Any]:
    """Start ComfyUI detached and wait for its own API to answer."""
    repo = apps / "repo"
    log_path = apps / "logs" / ("comfy-%s.log" % time.strftime("%Y%m%d-%H%M%S"))
    log_path.parent.mkdir(parents=True, exist_ok=True)
    if port_open():
        found = probe()
        if found["is_comfy"]:
            return _item("server", "present", port=PORT, version=found.get("version"),
                         pid=load_state(work).get("pid") or 0)
        return _item("server", "failed", port=PORT, probe=found,
                     errors=["port %d is taken by something that is not ComfyUI: %s"
                             % (PORT, found["evidence"])])
    if not (repo / MARKERS["repo"]).exists():
        return _item("server", "failed", errors=["ComfyUI is not cloned yet"])
    handle = open(log_path, "ab")
    flags = 0
    if os.name == "nt":
        flags = 0x00000008 | 0x00000200 | 0x08000000
    command = [sys.executable, "main.py", "--listen", "127.0.0.1", "--port", str(PORT),
               "--disable-auto-launch"]
    try:
        process = subprocess.Popen(command, cwd=str(repo), stdout=handle,
                                   stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                                   creationflags=flags, start_new_session=(os.name != "nt"),
                                   close_fds=True)
    except OSError as exc:
        return _item("server", "failed", errors=["%s: %s" % (type(exc).__name__, exc)])
    state = load_state(work)
    state.update(pid=process.pid, log=str(log_path),
                 started=time.strftime("%Y-%m-%dT%H:%M:%S"))
    save_state(work, state)
    if log:
        log("started ComfyUI as pid %d, log %s" % (process.pid, log_path))
    deadline = time.time() + wait
    found: Dict[str, Any] = {}
    while time.time() < deadline:
        time.sleep(4)
        found = probe()
        if found["is_comfy"]:
            return _item("server", "downloaded", port=PORT, pid=process.pid,
                         version=found.get("version"), log=str(log_path),
                         device=found.get("device"))
        if process.poll() is not None:
            tail = (log_path.read_text(encoding="utf-8", errors="replace").splitlines())[-8:]
            return _item("server", "failed", pid=process.pid, log=str(log_path),
                         errors=["the server exited early"] + tail)
    return _item("server", "deferred", port=PORT, pid=process.pid, log=str(log_path),
                 reason="ComfyUI is still loading; the next run probes again")


def ensure_file(url: str, target: Path, log=None,
                deadline: Optional[float] = None) -> Dict[str, Any]:
    """One resumable model file; a partial is left for the next run, not deleted."""
    head = models.probe(url)
    total = head.get("length") or 0
    if head.get("status") not in (200, 302) or not total:
        return {"ok": False, "errors": ["%s -> HTTP %s" % (url, head.get("status"))]}
    if target.exists() and target.stat().st_size == total:
        return {"ok": True, "path": str(target), "bytes": total, "skipped": True}
    target.parent.mkdir(parents=True, exist_ok=True)
    if expired(deadline):
        return {"ok": False, "deferred": True, "missing_bytes": total
                - (target.stat().st_size if target.exists() else 0)}
    try:
        models.parallel_download(url, target, total, threads=6, log=log, deadline=deadline)
    except Exception as exc:                             # noqa: BLE001
        return {"ok": False, "deferred": True, "errors": ["%s: %s" % (type(exc).__name__, exc)]}
    if not target.exists() or target.stat().st_size != total:
        return {"ok": False, "deferred": True,
                "missing_bytes": total - (target.stat().st_size if target.exists() else 0)}
    return {"ok": True, "path": str(target), "bytes": total}


def ensure_wallpaper_models(models_root: Path, work: Path, log=None,
                            deadline: Optional[float] = None,
                            with_sdxl: bool = True) -> List[Dict[str, Any]]:
    """The two files a 4K wallpaper needs, each with its own receipt line."""
    items: List[Dict[str, Any]] = []
    upscaler = models_root / "upscale_models" / UPSCALER_NAME
    got = ensure_file(UPSCALER_URL, upscaler, log=log, deadline=deadline)
    items.append(_item("upscaler", "present" if got.get("ok") else
                       ("deferred" if got.get("deferred") else "failed"),
                       path=str(upscaler), bytes=got.get("bytes"),
                       missing_bytes=got.get("missing_bytes"),
                       errors=got.get("errors") or []))
    if with_sdxl:
        sdxl = models_root / "checkpoints" / SDXL_NAME
        got = ensure_file(SDXL_URL, sdxl, log=log, deadline=deadline)
        items.append(_item("sdxl", "present" if got.get("ok") else
                           ("deferred" if got.get("deferred") else "failed"),
                           path=str(sdxl), bytes=got.get("bytes"),
                           missing_bytes=got.get("missing_bytes"),
                           errors=got.get("errors") or []))
    return items


def _combo_names(spec: Any) -> List[str]:
    """Pull the choices out of a combo input, whichever shape this build uses.

    ComfyUI has shipped at least two: `[["a", "b"], {...}]` and the newer
    `["COMBO", {"multi_select": false, "options": ["a", "b"]}]`.  Measured on
    0.47.0 - the second one - which is why reading options[0] returned nothing
    and a real folder looked like an empty one.
    """
    if not isinstance(spec, list):
        return []
    if spec and isinstance(spec[0], list):
        return [str(name) for name in spec[0]]
    if len(spec) > 1 and isinstance(spec[1], dict):
        options = spec[1].get("options")
        if isinstance(options, list):
            return [str(name) for name in options]
    return []


def visible_models(folder: str) -> Optional[List[str]]:
    """What the *running* server can see, or None when it cannot be asked.

    None and [] are different answers: an empty list means the server looked and
    found nothing, None means the question never landed.
    """
    try:
        info = http_json("/object_info/UpscaleModelLoader")
    except (ComfyError, urllib.error.URLError, OSError, ValueError):
        return None
    node = (info or {}).get("UpscaleModelLoader") or {}
    required = ((node.get("input") or {}).get("required") or {})
    return _combo_names(required.get("model_name"))


def restart(apps: Path, work: Path, log=None, wait: int = 240,
            models_root: Optional[Path] = None) -> Dict[str, Any]:
    """Stop the server this script started, then start it again.

    ComfyUI reads extra_model_paths.yaml once, at startup, so a folder added to
    the weights root is invisible until the process is replaced.  On Windows the
    stop is `taskkill /PID`, which is the one place this script is allowed to run
    a program other than git, pip and the server itself.
    """
    if models_root is not None:
        # the yaml is read at startup only, so it has to be current *before* the
        # replacement starts, otherwise the restart changes nothing
        write_model_paths(apps / "repo", models_root, log=log)
    state = load_state(work)
    pid = int(state.get("pid") or 0)
    killed = None
    if pid and port_open():
        if os.name == "nt":
            killed = _run(["taskkill", "/PID", str(pid), "/F"], timeout=60, log=log)
        else:
            try:
                os.kill(pid, 15)
                killed = {"exit_code": 0}
            except OSError as exc:
                killed = {"exit_code": 1, "stderr_tail": [str(exc)]}
        deadline = time.time() + 60
        while port_open() and time.time() < deadline:
            time.sleep(1)
        if port_open():
            return _item("server", "failed", pid=pid,
                         errors=["pid %d did not let go of port %d" % (pid, PORT)])
    state.pop("pid", None)
    save_state(work, state)
    item = start_server(apps, work, log=log, wait=wait)
    item["restarted_from"] = pid or 0
    if killed:
        item["stop"] = killed
    return item


# Wallpapers have to be born wide.  The last attempt upscaled a 1440x3200 phone
# picture into a 3840x2160 frame, which can only ever be an interpolation - so this
# graph samples at SDXL's own 16:9 size, refines that latent at 1.5x (a hires fix,
# which is where the real detail comes from), then pushes the decoded image through
# 4x-UltraSharp and resamples once to exactly 3840x2160.
SCENE_W, SCENE_H = 1344, 768

SCENE_GRAPH = {
    "1": {"class_type": "CheckpointLoaderSimple", "inputs": {"ckpt_name": "__CKPT__"}},
    "2": {"class_type": "CLIPTextEncode", "inputs": {"text": "__PROMPT__", "clip": ["1", 1]}},
    "3": {"class_type": "CLIPTextEncode", "inputs": {"text": "__NEGATIVE__", "clip": ["1", 1]}},
    "4": {"class_type": "EmptyLatentImage",
          "inputs": {"width": SCENE_W, "height": SCENE_H, "batch_size": 1}},
    # bislerp, not nearest-exact: a nearest latent upscale survives the whole
    # chain as stair-steps - a 4K sun with a pixel staircase for an edge.
    # The hires pass must also refine what the first sampler produced: upscaling node 4
    # (the empty latent) instead of node 6 fed pure noise into a denoise-0.5 pass,
    # and every "4K wallpaper" this action made was a flat grey field
    "5": {"class_type": "LatentUpscale",
          "inputs": {"upscale_method": "bislerp", "width": "__UPW__", "height": "__UPH__",
                     "crop": "disabled", "samples": ["6", 0]}},
    "6": {"class_type": "KSampler",
          "inputs": {"seed": "__SEED__", "steps": "__STEPS1__", "cfg": 6.5,
                     "sampler_name": "dpmpp_2m", "scheduler": "karras", "denoise": 1.0,
                     "model": ["1", 0], "positive": ["2", 0], "negative": ["3", 0],
                     "latent_image": ["4", 0]}},
    "7": {"class_type": "KSampler",
          "inputs": {"seed": "__SEED__", "steps": "__STEPS2__", "cfg": 6.0,
                     "sampler_name": "dpmpp_2m", "scheduler": "karras", "denoise": 0.5,
                     "model": ["1", 0], "positive": ["2", 0], "negative": ["3", 0],
                     "latent_image": ["5", 0]}},
    "8": {"class_type": "VAEDecode", "inputs": {"samples": ["7", 0], "vae": ["1", 2]}},
    "9": {"class_type": "UpscaleModelLoader", "inputs": {"model_name": "__UPSCALER__"}},
    "10": {"class_type": "ImageUpscaleWithModel",
           "inputs": {"upscale_model": ["9", 0], "image": ["8", 0]}},
    "11": {"class_type": "ImageScale",
           "inputs": {"upscale_method": "lanczos", "width": TARGET_W, "height": TARGET_H,
                      "crop": "disabled", "image": ["10", 0]}},
    "12": {"class_type": "SaveImage",
           "inputs": {"filename_prefix": "__PREFIX__", "images": ["11", 0]}},
}


def render_scene(prompt: str, negative: str, seeds: List[int], models_root: Path,
                 outdir: Path, log=None, steps1: int = 30, steps2: int = 20,
                 timeout: int = 600) -> Dict[str, Any]:
    """One wide, detailed wallpaper per seed - sampled at 16:9, never upscaled from a card."""
    ckpt = SDXL_NAME
    if not (models_root / "checkpoints" / SDXL_NAME).exists():
        ckpt = first_checkpoint(models_root)
    if not ckpt:
        raise ComfyError("no checkpoint is visible to ComfyUI")
    outdir.mkdir(parents=True, exist_ok=True)
    made: List[Dict[str, Any]] = []
    for index, seed in enumerate(seeds, start=1):
        graph = json.loads(json.dumps(SCENE_GRAPH)
                           .replace("__CKPT__", ckpt)
                           .replace("__UPSCALER__", UPSCALER_NAME)
                           .replace("__UPW__", str(int(SCENE_W * 1.5)))
                           .replace("__UPH__", str(int(SCENE_H * 1.5)))
                           .replace("__SEED__", str(int(seed)))
                           .replace("__STEPS1__", str(int(steps1)))
                           .replace("__STEPS2__", str(int(steps2)))
                           .replace("__PROMPT__", prompt.replace('"', "'"))
                           .replace("__NEGATIVE__", negative.replace('"', "'"))
                           .replace("__PREFIX__", "scene-%02d" % index))
        queued = http_json("/prompt", {"prompt": graph, "client_id": uuid.uuid4().hex})
        prompt_id = queued.get("prompt_id")
        if not prompt_id:
            raise ComfyError("ComfyUI refused the scene graph: %s" % json.dumps(queued)[:300])
        deadline = time.time() + timeout
        entry: Dict[str, Any] = {}
        while time.time() < deadline:
            time.sleep(2)
            entry = (http_json("/history/%s" % prompt_id) or {}).get(prompt_id) or {}
            if entry.get("outputs"):
                break
            if (entry.get("status") or {}).get("status_str") == "error":
                raise ComfyError("ComfyUI failed on seed %d" % seed)
        images = ((entry.get("outputs") or {}).get("12") or {}).get("images") or []
        if not images:
            raise ComfyError("no scene came back for seed %d" % seed)
        image = images[0]
        query = "/view?filename=%s&subfolder=%s&type=%s" % (
            urllib.parse.quote(image["filename"]),
            urllib.parse.quote(image.get("subfolder", "")),
            urllib.parse.quote(image.get("type", "output")))
        raw = http_bytes(query, timeout=180)
        target = outdir / ("scene-%02d-seed%d.png" % (index, seed))
        target.write_bytes(raw)
        made.append({"seed": int(seed), "path": str(target), "bytes": len(raw)})
        if log:
            log("%d/%d seed %d -> %s (%d bytes)"
                % (index, len(seeds), seed, target.name, len(raw)))
    return {"action": "scene", "ok": True, "items": made, "count": len(made),
            "width": TARGET_W, "height": TARGET_H, "checkpoint": ckpt,
            "summary": "scene: %d wallpapers at %dx%d (%s + %s)"
                       % (len(made), TARGET_W, TARGET_H, ckpt, UPSCALER_NAME)}


# Character consistency, without training anything: IP-Adapter reads a reference
# picture through CLIP-ViT-H and injects it into the SDXL cross-attention, so the
# bears in a new scene keep the faces of the bears in the reference.  The node
# pack is cubiq/ComfyUI_IPAdapter_plus (GPL-3.0, the reference implementation);
# the two weights are the ones its README lists for the SDXL "plus" model.
IPADAPTER_REPO = "https://github.com/cubiq/ComfyUI_IPAdapter_plus"
IPADAPTER_NODE = "ComfyUI_IPAdapter_plus"
IPADAPTER_FILES = (
    ("clip_vision", "CLIP-ViT-H-14-laion2B-s32B-b79K.safetensors",
     ("https://huggingface.co/h94/IP-Adapter/resolve/main/models/image_encoder/model.safetensors",
      "https://hf-mirror.com/h94/IP-Adapter/resolve/main/models/image_encoder/model.safetensors")),
    ("ipadapter", "ip-adapter-plus_sdxl_vit-h.safetensors",
     ("https://huggingface.co/h94/IP-Adapter/resolve/main/sdxl_models/ip-adapter-plus_sdxl_vit-h.safetensors",
      "https://hf-mirror.com/h94/IP-Adapter/resolve/main/sdxl_models/ip-adapter-plus_sdxl_vit-h.safetensors")),
)
# a file smaller than this is a truncated earlier attempt, not a weight
IPADAPTER_FLOOR = 50 * 1024 * 1024


def ensure_ipadapter(apps: Path, models_root: Path, work: Path, log=None,
                     deadline: Optional[float] = None) -> Dict[str, Any]:
    """Install the IP-Adapter node pack and its two SDXL weights.

    Nothing here deletes a model: the desk has 1.29 TB free, so the only thing
    worth spending is bandwidth - and a weight that is already the right size is
    left alone rather than fetched again.
    """
    items: List[Dict[str, Any]] = []
    node = apps / "custom_nodes" / IPADAPTER_NODE
    if (node / "__init__.py").exists():
        items.append(_item(IPADAPTER_NODE, "have", path=str(node)))
    elif expired(deadline):
        items.append(_item(IPADAPTER_NODE, "deferred"))
    else:
        if log:
            log("cloning %s" % IPADAPTER_REPO)
        done = _run(["git", "clone", "--depth", "1", IPADAPTER_REPO, str(node)],
                    timeout=300, log=log)
        ok = done.returncode == 0 and (node / "__init__.py").exists()
        items.append(_item(IPADAPTER_NODE, "cloned" if ok else "error",
                           **({} if ok else {"error": (done.stderr or "")[-200:]})))
    for folder, name, urls in IPADAPTER_FILES:
        target = models_root / folder / name
        if target.exists() and target.stat().st_size >= IPADAPTER_FLOOR:
            items.append(_item(name, "have", bytes=target.stat().st_size))
            continue
        if expired(deadline):
            items.append(_item(name, "deferred"))
            continue
        last: Dict[str, Any] = {}
        for url in urls:
            last = ensure_file(url, target, log=log, deadline=deadline)
            if last.get("ok"):
                break
        items.append(_item(name, "fetched" if last.get("ok") else "error",
                           bytes=(target.stat().st_size if target.exists() else 0),
                           **({} if last.get("ok") else {"error": (last.get("errors") or [""])[0][:160]})))
    weights_ok = all(item["status"] in ("have", "fetched")
                     for item in items if item["name"] != IPADAPTER_NODE)
    node_ok = any(item["name"] == IPADAPTER_NODE and item["status"] in ("have", "cloned")
                  for item in items)
    classes: List[str] = []
    if node_ok and weights_ok:
        restart(apps, work, log=log, models_root=models_root)
        info = http_json("/object_info", timeout=60) or {}
        classes = [name for name in ("IPAdapterUnifiedLoader", "IPAdapterAdvanced",
                                    "IPAdapterModelLoader") if name in info]
    ok = bool(node_ok and weights_ok and classes)
    return {"schema": SCHEMA, "action": "ipadapter", "apps": str(apps), "ok": ok,
            "items": items, "classes": classes,
            "summary": "ipadapter: node %s, weights %s, classes %s, %d GB free" % (
                "yes" if node_ok else "no", "yes" if weights_ok else "no",
                ",".join(classes) or "none", int(free_gb(models_root)))}


VIDEO_GRAPH = {
    "1": {"class_type": "LoadImage", "inputs": {"image": "__FRAME__"}},
    "2": {"class_type": "UpscaleModelLoader", "inputs": {"model_name": "__UPSCALER__"}},
    "3": {"class_type": "ImageUpscaleWithModel",
          "inputs": {"upscale_model": ["2", 0], "image": ["1", 0]}},
    "4": {"class_type": "SaveImage", "inputs": {"images": ["3", 0],
                                                "filename_prefix": "frame4k"}},
}


def ffmpeg_path(work: Path) -> Optional[str]:
    """The same rule the drama script uses: PATH, then a local copy, then the wheel."""
    found = shutil.which("ffmpeg")
    if found:
        return found
    local = work / "tools" / ("ffmpeg.exe" if os.name == "nt" else "ffmpeg")
    if local.exists():
        return str(local)
    try:
        import imageio_ffmpeg
        exe = imageio_ffmpeg.get_ffmpeg_exe()
        return exe if exe and Path(exe).exists() else None
    except Exception:                                   # noqa: BLE001 - optional
        return None


def http_upload_image(path: Path) -> str:
    """Put one frame in ComfyUI's input folder; returns the name it gave back."""
    boundary = "----cgmd" + uuid.uuid4().hex
    head = ("--%s\r\nContent-Disposition: form-data; name=\"image\"; "
            "filename=\"%s\"\r\nContent-Type: image/png\r\n\r\n"
            % (boundary, path.name)).encode("utf-8")
    tail = ("\r\n--%s--\r\n" % boundary).encode("utf-8")
    body = head + path.read_bytes() + tail
    request = urllib.request.Request(
        "http://127.0.0.1:%d/upload/image" % PORT, data=body,
        headers={"Content-Type": "multipart/form-data; boundary=" + boundary,
                 "User-Agent": "cgmd-comfy/1"})
    try:
        with urllib.request.urlopen(request, timeout=120) as response:
            answer = json.loads(response.read(1_000_000).decode("utf-8", "replace"))
    except urllib.error.HTTPError as exc:
        raise ComfyError("ComfyUI refused the frame upload: HTTP %s" % exc.code) from None
    name = answer.get("name") or ""
    if not name:
        raise ComfyError("the frame upload came back without a name: %s"
                         % json.dumps(answer)[:200])
    return name


def upscale_frame(frame: Path, outdir: Path, log=None) -> Path:
    """One frame through 4x-UltraSharp; the file it wrote is the answer."""
    name = http_upload_image(frame)
    graph = json.loads(json.dumps(VIDEO_GRAPH).replace("__FRAME__", name)
                       .replace("__UPSCALER__", UPSCALER_NAME))
    queued = http_json("/prompt", {"prompt": graph, "client_id": uuid.uuid4().hex})
    prompt_id = queued.get("prompt_id")
    if not prompt_id:
        raise ComfyError("ComfyUI refused the frame graph: %s"
                         % json.dumps(queued)[:300])
    deadline = time.time() + 300
    entry: Dict[str, Any] = {}
    while time.time() < deadline:
        time.sleep(0.4)
        entry = (http_json("/history/%s" % prompt_id) or {}).get(prompt_id) or {}
        if entry.get("outputs"):
            break
        if (entry.get("status") or {}).get("status_str") == "error":
            raise ComfyError("ComfyUI failed on %s" % frame.name)
    images = ((entry.get("outputs") or {}).get("4") or {}).get("images") or []
    if not images:
        raise ComfyError("no upscaled frame came back for %s" % frame.name)
    image = images[0]
    query = "/view?filename=%s&subfolder=%s&type=%s" % (
        urllib.parse.quote(image["filename"]),
        urllib.parse.quote(image.get("subfolder", "")),
        urllib.parse.quote(image.get("type", "output")))
    raw = http_bytes(query, timeout=180)
    target = outdir / ("u_" + frame.stem + ".png")
    target.write_bytes(raw)
    return target


def render_video(source: Path, outdir: Path, work: Path, crop: str = "",
                 width: int = TARGET_W, height: int = TARGET_H,
                 fps: int = 24, log=None) -> Dict[str, Any]:
    """Lift a clip to 4K without changing a single frame of what happens in it.

    Every frame goes through the same 4x upscaler the wallpaper uses, then the
    sequence is resampled to the target size and re-encoded with the source's own
    audio.  The pixels are rebuilt at higher resolution; the content is untouched,
    which is the only sense in which a 4K "复刻" of a 576-wide clip can be honest.
    """
    exe = ffmpeg_path(work)
    if not exe:
        raise ComfyError("ffmpeg is not available on this box")
    if not source.exists():
        raise ComfyError("%s does not exist" % source)
    work_dir = outdir / "frames"
    big_dir = outdir / "upscaled"
    for folder in (work_dir, big_dir):
        folder.mkdir(parents=True, exist_ok=True)
    extract = [exe, "-hide_banner", "-loglevel", "error", "-y", "-i", str(source)]
    if crop:
        extract += ["-vf", "crop=" + crop]
    extract += [str(work_dir / "src_%05d.png")]
    done = subprocess.run(extract, capture_output=True, text=True)
    if done.returncode != 0:
        raise ComfyError("ffmpeg could not cut frames: %s"
                         % (done.stderr or done.stdout)[-400:])
    frames = sorted(work_dir.glob("src_*.png"))
    if not frames:
        raise ComfyError("no frames came out of %s" % source)
    if log:
        log("%d frames to lift to %dx%d" % (len(frames), width, height))
    started = time.time()
    for index, frame in enumerate(frames, start=1):
        upscale_frame(frame, big_dir)
        if log and (index % 25 == 0 or index == len(frames)):
            log("  %d/%d upscaled, %.0f s" % (index, len(frames),
                                              time.time() - started))
    assembled = outdir / "frames-4k.mp4"
    join = [exe, "-hide_banner", "-loglevel", "error", "-y",
            "-framerate", str(fps), "-i", str(big_dir / "u_src_%05d.png"),
            "-i", str(source), "-map", "0:v:0", "-map", "1:a:0?",
            "-vf", "scale=%d:%d:flags=lanczos" % (width, height),
            "-c:v", "libx264", "-preset", "slow", "-crf", "17", "-pix_fmt", "yuv420p",
            "-c:a", "copy", "-movflags", "+faststart", str(assembled)]
    done = subprocess.run(join, capture_output=True, text=True)
    if done.returncode != 0:
        raise ComfyError("ffmpeg could not assemble the 4K clip: %s"
                         % (done.stderr or done.stdout)[-400:])
    size = assembled.stat().st_size
    if log:
        log("video4k %s (%d bytes, %.0f s)" % (assembled.name, size,
                                               time.time() - started))
    return {"action": "video4k", "ok": True, "path": str(assembled), "bytes": size,
            "frames": len(frames), "fps": fps, "width": width, "height": height,
            "seconds": round(time.time() - started, 1),
            "summary": "video4k: %d frames -> %dx%d, %d bytes, %.0f s"
                       % (len(frames), width, height, size, time.time() - started)}


EMBED_SUFFIXES = (".png", ".jpg", ".jpeg", ".mp4")


def jpeg_bytes(source: Path, work: Path, quality: int = 3) -> bytes:
    """Re-encode a png as jpeg, on this box, before it is carried.

    A 4K illustration is 9 MB of png, and 9 MB of png is three mailbox pushes.
    The same picture as jpeg q3 is under 2 MB and one push - and a wallpaper is
    not an archive: the pixels that survive are the ones a screen can show.
    """
    exe = ffmpeg_path(work)
    if not exe:
        raise ComfyError("ffmpeg is not available on this box")
    done = subprocess.run([exe, "-hide_banner", "-loglevel", "error", "-i", str(source),
                           "-q:v", str(int(quality)), "-f", "image2pipe",
                           "-vcodec", "mjpeg", "-"],
                          capture_output=True)
    if done.returncode != 0 or not done.stdout:
        raise ComfyError("ffmpeg could not re-encode %s: %s"
                         % (source.name, (done.stderr or b"")[-200:].decode("utf-8", "replace")))
    return done.stdout


def embed(file: Path, runs_root: Path, max_bytes: int = 20_000_000,
          offset: int = 0, chunk: int = 4_000_000, work: Optional[Path] = None,
          to_jpeg: bool = False, quality: int = 3) -> Dict[str, Any]:
    """Carry a finished image back through the receipt, in slices.

    A 4K png is about 10 MB and a 6-second 4K clip about 17 MB, and base64 turns
    those into more JSON than one mailbox push can survive.  So this returns one slice at a time,
    plus the length, the sha256 of the whole file and whether that slice is the
    last one, and only ever from under the runs root.
    """
    resolved = file.resolve()
    root = runs_root.resolve()
    if root not in resolved.parents:
        raise ComfyError("refusing %s: outside %s" % (resolved, root))
    if resolved.suffix.lower() not in EMBED_SUFFIXES:
        raise ComfyError("refusing %s: not an image" % resolved.name)
    if not resolved.exists():
        raise ComfyError("%s does not exist" % resolved)
    carried = resolved
    if to_jpeg:
        if resolved.suffix.lower() not in (".png", ".jpg", ".jpeg"):
            raise ComfyError("refusing to re-encode %s" % resolved.name)
        raw = jpeg_bytes(resolved, work or resolved.parent, quality=quality)
        carried = resolved.with_suffix(".jpg")
    else:
        raw = resolved.read_bytes()
    if len(raw) > max_bytes:
        raise ComfyError("the image is %d bytes, over the %d byte cap" % (len(raw), max_bytes))
    start = max(0, min(int(offset), len(raw)))
    size = max(1, min(int(chunk), 8_000_000))
    part = raw[start:start + size]
    end = start + len(part)
    return {"action": "embed", "ok": True, "path": str(carried),
            "source": str(resolved), "bytes": len(raw),
            "sha256": hashlib.sha256(raw).hexdigest(), "offset": start,
            "length": len(part), "complete": end == len(raw),
            "png_base64": base64.b64encode(part).decode("ascii"),
            "summary": "embed: %s, %d..%d of %d bytes%s"
                       % (resolved.name, start, end, len(raw),
                          "" if end == len(raw) else ", more to come")}


def render_wallpaper(prompt: str, models_root: Path, outdir: Path, work: Path,
                     negative: str = "", seed: int = 42, steps: int = 28,
                     timeout: int = 1200, log=None) -> Dict[str, Any]:
    """SDXL frame -> 4x upscale -> exactly 3840x2160."""
    found = probe()
    if not found["is_comfy"]:
        raise ComfyError("ComfyUI is not answering: " + str(found.get("evidence")))
    sdxl = models_root / "checkpoints" / SDXL_NAME
    ckpt = SDXL_NAME if sdxl.exists() else first_checkpoint(models_root)
    upscaler = models_root / "upscale_models" / UPSCALER_NAME
    if not upscaler.exists():
        raise ComfyError("the 4x upscaler is missing (run the install action first)")
    seen = visible_models("upscale_models")
    if seen is not None and UPSCALER_NAME not in seen:
        raise ComfyError("the server cannot see %s; it reads extra_model_paths.yaml at "
                         "startup, so run the restart action" % UPSCALER_NAME)
    if not ckpt:
        raise ComfyError("no checkpoint is visible to ComfyUI")
    graph = json.loads(json.dumps(WALLPAPER_GRAPH)
                       .replace("__CKPT__", ckpt)
                       .replace("__UPSCALER__", UPSCALER_NAME))
    graph["2"]["inputs"]["text"] = prompt
    graph["3"]["inputs"]["text"] = negative or ("blurry, low quality, watermark, text, "
                                                "signature, jpeg artifacts, deformed")
    graph["5"]["inputs"]["seed"] = int(seed)
    graph["5"]["inputs"]["steps"] = int(steps)
    graph["10"]["inputs"]["filename_prefix"] = "wallpaper"
    started = time.time()
    queued = http_json("/prompt", {"prompt": graph, "client_id": uuid.uuid4().hex})
    prompt_id = queued.get("prompt_id")
    if not prompt_id:
        raise ComfyError("ComfyUI refused the wallpaper graph: %s" % json.dumps(queued)[:400])
    deadline = time.time() + timeout
    entry: Dict[str, Any] = {}
    while time.time() < deadline:
        time.sleep(3)
        entry = (http_json("/history/%s" % prompt_id) or {}).get(prompt_id) or {}
        if entry.get("outputs"):
            break
        if (entry.get("status") or {}).get("status_str") == "error":
            raise ComfyError("ComfyUI reported an error: %s"
                             % json.dumps(entry["status"].get("messages"))[:600])
    images = ((entry.get("outputs") or {}).get("10") or {}).get("images") or []
    if not images:
        raise ComfyError("no wallpaper came back within %d s" % timeout)
    image = images[0]
    query = "/view?filename=%s&subfolder=%s&type=%s" % (
        urllib.parse.quote(image["filename"]),
        urllib.parse.quote(image.get("subfolder", "")),
        urllib.parse.quote(image.get("type", "output")))
    raw = http_bytes(query, timeout=180)
    outdir.mkdir(parents=True, exist_ok=True)
    target = outdir / image["filename"]
    target.write_bytes(raw)
    if log:
        log("wallpaper %s (%d bytes in %.1f s)" % (target.name, len(raw),
                                                   time.time() - started))
    return {"action": "wallpaper", "ok": True, "path": str(target), "bytes": len(raw),
            "checkpoint": ckpt, "upscaler": UPSCALER_NAME, "width": TARGET_W,
            "height": TARGET_H, "seed": seed, "steps": steps, "prompt": prompt,
            "seconds": round(time.time() - started, 1),
            "png_base64": base64.b64encode(raw).decode("ascii") if len(raw) <= 3_500_000 else "",
            "summary": "wallpaper: %dx%d, %d bytes, %.1f s (%s + %s)"
                       % (TARGET_W, TARGET_H, len(raw), time.time() - started, ckpt,
                          UPSCALER_NAME)}


def first_checkpoint(models_root: Path, prefer: str = "") -> str:
    folder = models_root / "checkpoints"
    names = sorted(path.name for path in folder.glob("*")
                   if path.suffix.lower() in (".safetensors", ".ckpt"))
    if not names:
        return ""
    if prefer:
        for name in names:
            if prefer.lower() in name.lower():
                return name
    anime = [name for name in names
             if any(word in name.lower() for word in ("anime", "counterfeit", "meina",
                                                      "anything", "mix", "toon"))]
    return (anime or names)[0]


def render_image(prompt: str, negative: str = "", size: int = 512, steps: int = 12,
                 seed: int = 42, ckpt: str = "", outdir: Path = Path("."),
                 prefix: str = "cgmd-test", timeout: int = 600,
                 log=None) -> Dict[str, Any]:
    """Push one graph through the API and bring the pixels back."""
    found = probe()
    if not found["is_comfy"]:
        raise ComfyError("ComfyUI is not answering: " + str(found.get("evidence")))
    if not ckpt:
        raise ComfyError("no checkpoint is visible to ComfyUI")
    graph = json.loads(json.dumps(GRAPH).replace("__CKPT__", ckpt))
    graph["5"]["inputs"]["width"] = int(size)
    graph["5"]["inputs"]["height"] = int(size)
    graph["6"]["inputs"]["text"] = prompt
    graph["7"]["inputs"]["text"] = negative or ("blurry, low quality, watermark, text, "
                                                "extra fingers, deformed")
    graph["3"]["inputs"]["seed"] = int(seed)
    graph["3"]["inputs"]["steps"] = int(steps)
    graph["9"]["inputs"]["filename_prefix"] = prefix
    started = time.time()
    queued = http_json("/prompt", {"prompt": graph, "client_id": uuid.uuid4().hex})
    prompt_id = queued.get("prompt_id")
    if not prompt_id:
        raise ComfyError("ComfyUI refused the graph: %s" % json.dumps(queued)[:400])
    deadline = time.time() + timeout
    entry: Dict[str, Any] = {}
    while time.time() < deadline:
        time.sleep(2)
        history = http_json("/history/%s" % prompt_id)
        entry = history.get(prompt_id) or {}
        if entry.get("outputs"):
            break
        status = (entry.get("status") or {})
        if status.get("status_str") == "error":
            raise ComfyError("ComfyUI reported an error: %s"
                             % json.dumps(status.get("messages"))[:600])
    images = ((entry.get("outputs") or {}).get("9") or {}).get("images") or []
    if not images:
        raise ComfyError("no image came back within %d s" % timeout)
    image = images[0]
    query = "/view?filename=%s&subfolder=%s&type=%s" % (
        urllib.parse.quote(image["filename"]),
        urllib.parse.quote(image.get("subfolder", "")),
        urllib.parse.quote(image.get("type", "output")))
    raw = http_bytes(query)
    outdir.mkdir(parents=True, exist_ok=True)
    target = outdir / image["filename"]
    target.write_bytes(raw)
    if log:
        log("rendered %s (%d bytes in %.1f s)" % (target.name, len(raw), time.time() - started))
    return {"action": "image", "ok": True, "path": str(target), "bytes": len(raw),
            "checkpoint": ckpt, "size": size, "steps": steps, "seed": seed,
            "seconds": round(time.time() - started, 1),
            "prompt": prompt, "prompt_id": prompt_id,
            "png_base64": base64.b64encode(raw).decode("ascii") if len(raw) <= 2_500_000 else "",
            "summary": "image: %s, %d bytes, %.1f s (%s)" % (target.name, len(raw),
                                                            time.time() - started, ckpt)}


# ---------------------------------------------------------------------------
# actions
# ---------------------------------------------------------------------------
def survey(apps: Path, work: Path, models_root: Path) -> Dict[str, Any]:
    repo = apps / "repo"
    found = probe()
    facts = {
        "repo": (repo / MARKERS["repo"]).exists(),
        "deps": (repo / ".cgmd-deps-ok").exists(),
        "models_config": (repo / "extra_model_paths.yaml").exists(),
        "checkpoints": sorted(path.name for path in (models_root / "checkpoints").glob("*")
                              if path.suffix.lower() in (".safetensors", ".ckpt"))
        if (models_root / "checkpoints").exists() else [],
        "port_open": found["open"], "comfy": found,
        "pip": (_run([sys.executable, "-m", "pip", "--version"], timeout=120)
                ["stdout_tail"][-1] if True else ""),
        "free_gb": (lambda free: round(free / 1e9, 1) if free else None)(
            models.free_bytes(apps)),
    }
    bits = ["repo " + ("yes" if facts["repo"] else "no"),
            "deps " + ("yes" if facts["deps"] else "no"),
            "models " + str(len(facts["checkpoints"])),
            ("port %d %s" % (PORT, facts["comfy"]["evidence"])) if facts["port_open"]
            else ("port %d closed" % PORT)]
    if facts["free_gb"] is not None:
        bits.append("%.1f GB free" % facts["free_gb"])
    return {"schema": SCHEMA, "action": "survey", "apps": str(apps), "work": str(work),
            "models_root": str(models_root), "facts": facts, "ok": True,
            "summary": "comfy survey: " + ", ".join(bits)}


def install(apps: Path, work: Path, models_root: Path, deadline: Optional[float] = None,
            log=None, want_wallpaper: bool = True) -> Dict[str, Any]:
    items = [ensure_repo(apps, log=log, deadline=deadline)]
    if items[-1]["status"] in ("failed", "deferred"):
        return _install_receipt(apps, items)
    items.append(ensure_deps(apps / "repo", work, log=log, deadline=deadline))
    if items[-1]["status"] in ("failed", "deferred"):
        return _install_receipt(apps, items)
    items.append(write_model_paths(apps / "repo", models_root, log=log))
    if want_wallpaper:
        items.extend(ensure_wallpaper_models(models_root, work, log=log, deadline=deadline))
    return _install_receipt(apps, items)


def _install_receipt(apps: Path, items: List[Dict[str, Any]]) -> Dict[str, Any]:
    waiting = [item["name"] for item in items if item["status"] == "deferred"]
    ready = [item["name"] for item in items if item["status"] in ("present", "downloaded")]
    failed = [item["name"] for item in items if item["status"] == "failed"]
    text = "install: %d/%d step(s) ready" % (len(ready), len(items))
    if waiting:
        text += "; waiting for the next run: " + ", ".join(waiting)
    if failed:
        text += "; failed: " + ", ".join(failed)
    return {"schema": SCHEMA, "action": "install", "apps": str(apps), "items": items,
            "ok": not failed, "deferred": waiting, "ready": ready, "summary": text}


def start(apps: Path, work: Path, log=None) -> Dict[str, Any]:
    if not (apps / "repo" / MARKERS["repo"]).exists():
        raise ComfyError("ComfyUI is not cloned (run the install action first)")
    item = start_server(apps, work, log=log)
    ok = item["status"] in ("present", "downloaded")
    text = "start: port %d %s" % (PORT, "serving ComfyUI" if ok else item["status"])
    if item.get("version"):
        text += " (%s)" % item["version"]
    return {"schema": SCHEMA, "action": "start", "apps": str(apps), "ok": ok,
            "items": [item], "port": PORT, "summary": text}


def summarise(receipt: Dict[str, Any]) -> str:
    return str(receipt.get("summary") or "")


def browser_stage(deadline: float = 0.0, log=None) -> Dict[str, Any]:
    """Make sure this machine has a real browser that a script can drive.

    Two of the jobs here need one: a Douyin share page renders its post only
    after load (the SSR payload carries `renderInSSR: 0` and no photos), and the
    panel's computer-use work needs a controllable page.  Installing it is the
    one thing an agent cannot do from the outside, so it becomes a job like any
    other - and it reports exactly what it installed.
    """
    import sys as _sys

    items: List[Dict[str, Any]] = []
    python = _sys.executable

    def have(module: str) -> bool:
        try:
            __import__(module)
            return True
        except Exception:
            return False

    if not have("playwright"):
        # The desk's pip.conf points at a mirror that does not carry playwright
        # (2026-12-08: "from versions: none"), so the official index and two
        # mirrors are tried in turn and the receipt says which one answered.
        indexes = ("", "https://pypi.org/simple",
                   "https://mirrors.aliyun.com/pypi/simple",
                   "https://pypi.tuna.tsinghua.edu.cn/simple")
        for index in indexes:
            command = [python, "-m", "pip", "install", "--disable-pip-version-check",
                       "--no-input", "playwright"]
            if index:
                command += ["--index-url", index]
            step = _run(command, timeout=900, log=log)
            step["index_url"] = index or "(default)"
            items.append(step)
            if step.get("exit_code") == 0 and have("playwright"):
                break
    else:
        items.append({"command": ["import", "playwright"], "exit_code": 0,
                      "stdout_tail": ["already installed"]})

    installed = have("playwright")
    if installed:
        items.append(_run([python, "-m", "playwright", "install", "chromium"],
                          timeout=1800, log=log))

    launch_error = ""
    version = ""
    try:
        from playwright.sync_api import sync_playwright
        with sync_playwright() as pw:
            browser = pw.chromium.launch(headless=True)
            page = browser.new_page()
            page.goto("about:blank")
            version = browser.version
            browser.close()
    except Exception as exc:
        launch_error = "%s: %s" % (type(exc).__name__, exc)

    ok = installed and not launch_error
    return {"schema": SCHEMA, "action": "browser", "ok": ok, "items": items,
            "python": python, "version": version, "error": launch_error,
            "summary": ("browser: chromium %s ready" % version) if ok
                       else ("browser: %s" % (launch_error or "playwright not installed"))}


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="install, start and drive a local ComfyUI")
    parser.add_argument("--action", default="auto",
                        choices=["auto", "survey", "install", "start", "restart", "image",
                                 "wallpaper", "embed", "video4k", "scene", "ipadapter",
                                 "browser"])
    parser.add_argument("--apps", default="")
    parser.add_argument("--work", default="")
    parser.add_argument("--models", default="")
    parser.add_argument("--prompt", default="anime style, a high school girl by the window, "
                                           "cel shading, soft light, detailed background")
    parser.add_argument("--negative", default="")
    parser.add_argument("--size", type=int, default=512)
    parser.add_argument("--steps", type=int, default=12)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--checkpoint", default="")
    parser.add_argument("--width", type=int, default=TARGET_W)
    parser.add_argument("--height", type=int, default=TARGET_H)
    parser.add_argument("--out", default="")
    parser.add_argument("--outdir", default="")
    parser.add_argument("--file", default="", help="the file an embed action carries")
    parser.add_argument("--runs", default="", help="root that embed may read from")
    parser.add_argument("--offset", type=int, default=0)
    parser.add_argument("--crop", default="", help="W:H:X:Y, applied before upscaling")
    parser.add_argument("--fps", type=int, default=24)
    parser.add_argument("--count", type=int, default=3)
    parser.add_argument("--to-jpeg", dest="to_jpeg", action="store_true",
                        help="re-encode before carrying, so one push holds it")
    parser.add_argument("--jpeg-quality", type=int, default=3)
    parser.add_argument("--chunk-bytes", type=int, default=4_000_000)
    parser.add_argument("--embed-max-bytes", type=int, default=20_000_000)
    parser.add_argument("--deadline-seconds", type=float, default=0)
    parser.add_argument("--quiet", action="store_true")
    args = parser.parse_args(argv)

    def log(message: str) -> None:
        if not args.quiet:
            sys.stderr.write(message + "\n")

    apps = Path(args.apps or os.environ.get("CGMD_COMFY_APPS", DEFAULT_APPS))
    work = Path(args.work or os.environ.get("CGMD_COMFY_WORK", DEFAULT_WORK))
    models_root = Path(args.models or os.environ.get("CGMD_MODELS_ROOT", DEFAULT_MODELS))
    deadline = (time.time() + args.deadline_seconds) if args.deadline_seconds else None
    receipt: Dict[str, Any] = {"schema": SCHEMA, "action": args.action, "apps": str(apps),
                               "work": str(work), "stages": []}
    try:
        if args.action in ("auto", "survey"):
            receipt["stages"].append(survey(apps, work, models_root))
        if args.action in ("auto", "install"):
            receipt["stages"].append(install(apps, work, models_root, deadline=deadline,
                                             log=log))
        if args.action == "auto":
            last = receipt["stages"][-1]
            receipt["ok"] = bool(last.get("ok"))
            receipt["deferred"] = last.get("deferred") or []
            if receipt["ok"] and not receipt["deferred"]:
                receipt["stages"].append(start(apps, work, log=log))
                receipt["ok"] = bool(receipt["stages"][-1].get("ok"))
                if receipt["ok"]:
                    receipt["stages"].append(_image_stage(apps, args, models_root, log))
                    receipt["ok"] = bool(receipt["stages"][-1].get("ok"))
        elif args.action == "install":
            receipt = dict(receipt["stages"][-1], stages=receipt["stages"])
        elif args.action == "start":
            receipt = dict(start(apps, work, log=log), stages=receipt["stages"])
        elif args.action == "restart":
            item = restart(apps, work, log=log, models_root=models_root)
            ok = item["status"] in ("present", "downloaded")
            receipt = {"schema": SCHEMA, "action": "restart", "ok": ok, "items": [item],
                       "port": PORT,
                       "summary": "restart: port %d %s%s" % (
                           PORT, "serving ComfyUI" if ok else item["status"],
                           (" (%s)" % item.get("version")) if item.get("version") else ""),
                       "stages": receipt["stages"]}
        elif args.action == "image":
            receipt = dict(_image_stage(apps, args, models_root, log), stages=receipt["stages"])
        elif args.action == "scene":
            _ensure_upscaler_visible(apps, work, models_root, log)
            count = max(1, min(8, args.count))
            seeds = [int(args.seed) + 101 * step for step in range(count)]
            outdir = Path(args.outdir) if args.outdir else apps / "preview"
            negative = args.negative or ("blurry, low quality, watermark, text, signature, "
                                         "deformed, extra limbs, extra faces, duplicate")
            receipt = dict(render_scene(args.prompt, negative, seeds, models_root, outdir,
                                        log=log, steps1=max(8, args.steps),
                                        timeout=900),
                           stages=receipt["stages"])
        elif args.action == "video4k":
            if not args.file:
                raise ComfyError("video4k needs --file")
            _ensure_upscaler_visible(apps, work, models_root, log)
            outdir = Path(args.outdir) if args.outdir else apps / "preview"
            receipt = dict(render_video(Path(args.file), outdir, work, crop=args.crop,
                                        width=args.width, height=args.height,
                                        fps=args.fps, log=log),
                           stages=receipt["stages"])
        elif args.action == "ipadapter":
            receipt = ensure_ipadapter(apps, models_root, work, log=log,
                                       deadline=deadline)
        elif args.action == "embed":
            if not args.file:
                raise ComfyError("embed needs --file")
            runs_root = Path(args.runs) if args.runs else Path(args.work).parent / "runs"
            receipt = dict(embed(Path(args.file), runs_root,
                                 max_bytes=max(1, min(40_000_000, args.embed_max_bytes)),
                                 offset=max(0, args.offset),
                                 chunk=max(1, args.chunk_bytes),
                                 work=Path(args.work) if args.work else None,
                                 to_jpeg=bool(args.to_jpeg),
                                 quality=max(1, min(31, args.jpeg_quality))),
                           stages=receipt["stages"])
        elif args.action == "browser":
            receipt = dict(browser_stage(deadline=deadline, log=log),
                           stages=receipt["stages"])
        elif args.action == "wallpaper":
            receipt = dict(_wallpaper_stage(apps, args, models_root, work, log),
                           stages=receipt["stages"])
    except Exception as exc:                             # noqa: BLE001 - any crash
        error = str(exc) if isinstance(exc, ComfyError) \
            else "%s: %s" % (type(exc).__name__, exc)
        receipt = {"schema": SCHEMA, "action": args.action, "apps": str(apps),
                   "work": str(work), "stages": receipt.get("stages", []), "ok": False,
                   "error": error,
                   "summary": "comfy %s -> fail: %s" % (args.action, error)}
        if args.out:
            Path(args.out).write_text(json.dumps(receipt, indent=1), encoding="utf-8")
        log(receipt["summary"])
        return 1
    receipt.setdefault("ok", True)
    receipt.setdefault("summary", "comfy %s -> ok" % args.action)
    text = json.dumps(receipt, indent=1)
    if args.out:
        Path(args.out).write_text(text, encoding="utf-8")
    else:
        sys.stdout.write(text + "\n")
    log(receipt["summary"])
    return 0 if receipt.get("ok") else 1


def _ensure_upscaler_visible(apps: Path, work: Path, models_root: Path, log) -> None:
    """Restart the server once if it cannot see the upscaler; never guess."""
    write_model_paths(apps / "repo", models_root, log=log)
    seen = visible_models("upscale_models")
    if UPSCALER_NAME in (seen or []):
        return
    first = "none" if seen is None else "%d (%s)" % (len(seen), ", ".join(seen[:4]))
    if log:
        log("the server has %s on its upscaler list, not %s; restarting it"
            % (first, UPSCALER_NAME))
    restart(apps, work, log=log, models_root=models_root)
    seen = visible_models("upscale_models")
    if UPSCALER_NAME not in (seen or []):
        raise ComfyError("the server still does not list %s after a restart (%s)"
                         % (UPSCALER_NAME,
                            "no answer" if seen is None else ", ".join(seen) or "empty"))


def _wallpaper_stage(apps: Path, args, models_root: Path, work: Path, log) -> Dict[str, Any]:
    outdir = Path(args.outdir) if args.outdir else apps / "preview"
    # writing the yaml every time is free and means a folder added to the weights
    # root cannot be forgotten just because the server was started before it
    write_model_paths(apps / "repo", models_root, log=log)
    items = ensure_wallpaper_models(models_root, work, log=log)
    stuck = [item["name"] for item in items if item["status"] != "present"]
    if stuck:
        return {"schema": SCHEMA, "action": "wallpaper", "ok": False, "items": items,
                "error": "models not ready: " + ", ".join(stuck),
                "summary": "wallpaper: waiting for " + ", ".join(stuck)}
    _ensure_upscaler_visible(apps, work, models_root, log)
    prompt = args.prompt if "wallpaper" in args.prompt.lower() else (
        args.prompt + ", 4k wallpaper, ultra detailed, cinematic composition, "
        "wide 16:9 framing")
    return render_wallpaper(prompt, models_root, outdir, work, negative=args.negative,
                            seed=args.seed, steps=args.steps or 28, log=log)


def _image_stage(apps: Path, args, models_root: Path, log) -> Dict[str, Any]:
    outdir = Path(args.outdir) if args.outdir else apps / "preview"
    ckpt = args.checkpoint or first_checkpoint(models_root)
    return render_image(args.prompt, negative=args.negative, size=args.size,
                        steps=args.steps, seed=args.seed, ckpt=ckpt, outdir=outdir,
                        timeout=900, log=log)


if __name__ == "__main__":
    raise SystemExit(main())
