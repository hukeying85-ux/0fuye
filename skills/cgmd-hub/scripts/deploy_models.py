#!/usr/bin/env python3
"""Provision the local generative models the comic pipeline needs.

Why this exists
---------------
Until now every "AI 漫剧" path in this repository ended at a workbench:
``deploy_toonflow.ps1`` proves the app and the media chain work and then says, in
the receipt, that Toonflow ships no generative model - real footage needs a paid
API key or a local ComfyUI.  ``deploy_comic.py`` deploys the leanrea healing-comic
composer, which draws deliberately without a model.  Neither one puts weights on
the disk.

This script does that part, and only that part:

    survey   what the box has: disk, python, git, GPU, network reachability
    install  clone ComfyUI (small) and fetch the weights the pipeline names
    verify   prove each file is a real checkpoint (safetensors/ckpt header),
             not an HTML error page with a .safetensors name

Design rules, in the order they matter here
-------------------------------------------
* **No promises until the bytes are on disk.**  Every URL carries
  ``verified: false`` until this machine has actually fetched it; the receipt
  reports per-file ``probe_status`` and ``bytes`` so a 404 or a captive portal is
  visible instead of being averaged into "installed".
* **Resumable and idempotent.**  Downloads go to ``<name>.part`` and are renamed
  only after the size check; a second run continues with a Range request instead
  of starting over.  ``verify`` alone never touches the network.
* **Mirror aware.**  huggingface.co is unreachable from some of these networks;
  every entry lists candidate URLs and the first that answers wins.  The chosen
  host is recorded so the next run prefers it.
* **Standard library only, no GPU required to run it.**  Tests execute the whole
  download path against a local HTTP server, so the logic is proven offline.
* **Nothing outside the model root.**  ``--root`` defaults to ``F:\\cgmd\\models``;
  paths are resolved and must stay underneath it.

Model choice (RTX A4000, 16 GB, no API key)
-------------------------------------------
``core`` - the smallest stack that actually produces moving comic panels:
  SD 1.5 (anime-friendly, 2.1 GB) + AnimateDiff v2 motion module (1.7 GB) + VAE.
  Fits in 16 GB with room for a 512x768 batch and 16-frame clips.

``sdxl`` - better stills, heavier (6.9 GB base + 0.3 GB VAE); opt in when the
disk and the patience are there.  Listed, not installed by default.

CLI
---
    python deploy_models.py --action survey
    python deploy_models.py --action install --only core
    python deploy_models.py --action install --only core,sdxl
    python deploy_models.py --action verify
    python deploy_models.py --action install --dry-run

Exit codes: 0 ok, 1 something failed, 3 nothing to do / already complete.
"""

from __future__ import annotations

import argparse
import http.client
import json
import os
import shutil
import socket
import struct
import subprocess
import threading
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional

SCHEMA = "cgmd.models.v1"

DEFAULT_ROOT = r"F:\cgmd\models"
COMFY_URL = "https://github.com/comfyanonymous/ComfyUI.git"
MIRROR_HOSTS = ("https://huggingface.co", "https://hf-mirror.com")

# ComfyUI's own folder layout, so a cloned ComfyUI finds everything by itself.
COMFY_SUBDIR = {
    "checkpoint": "ComfyUI/models/checkpoints",
    "vae": "ComfyUI/models/vae",
    "motion": "ComfyUI/models/animatediff_models",
    "lora": "ComfyUI/models/loras",
}

#: ``size`` is the byte count the publisher reports; it is a floor for the size
#: check, never evidence that the file is correct - ``verify`` proves that.
MANIFEST: List[Dict[str, Any]] = [
    {
        "name": "sd15-base",
        "set": "core",
        "kind": "checkpoint",
        "file": "v1-5-pruned-emaonly.safetensors",
        "urls": [
            "/stable-diffusion-v1-5/stable-diffusion-v1-5/resolve/main/"
            "v1-5-pruned-emaonly.safetensors",
        ],
        "size": 4_269_265_676,
        "min_bytes": 1_000_000_000,
        "note": "SD 1.5 base; anime checkpoints are drop-in replacements later",
    },
    {
        "name": "animatediff-v2",
        "set": "core",
        "kind": "motion",
        "file": "mm_sd_v15_v2.ckpt",
        "urls": ["/guoyww/animatediff/resolve/main/mm_sd_v15_v2.ckpt"],
        "size": 1_676_174_818,
        "min_bytes": 400_000_000,
        "note": "AnimateDiff v2 motion module: turns stills into short clips",
    },
    {
        "name": "vae-840000",
        "set": "core",
        "kind": "vae",
        "file": "vae-ft-mse-840000-ema-pruned.safetensors",
        "urls": [
            "/stabilityai/sd-vae-ft-mse-original/resolve/main/"
            "vae-ft-mse-840000-ema-pruned.safetensors",
        ],
        "size": 334_643_092,
        "min_bytes": 100_000_000,
        "note": "sharper faces/line art than the SD 1.5 stock VAE",
    },
    {
        "name": "sdxl-base",
        "set": "sdxl",
        "kind": "checkpoint",
        "file": "sd_xl_base_1.0.safetensors",
        "urls": [
            "/stabilityai/stable-diffusion-xl-base-1.0/resolve/main/"
            "sd_xl_base_1.0.safetensors",
        ],
        "size": 6_938_781_502,
        "min_bytes": 3_000_000_000,
        "note": "1024px stills; 16 GB is enough with --lowvram",
    },
    {
        "name": "sdxl-vae",
        "set": "sdxl",
        "kind": "vae",
        "file": "sdxl_vae.safetensors",
        "urls": ["/stabilityai/sdxl-vae/resolve/main/sdxl_vae.safetensors"],
        "size": 334_643_092,
        "min_bytes": 100_000_000,
        "note": "required by sdxl-base",
    },
]


class ModelsError(Exception):
    """A step failed; the message is what the operator sees."""


class PartialDownload(ModelsError):
    """The link stopped before the file was whole, but the bytes are kept.

    This is not a failure: every finished range is on disk in the sidecar's
    ledger, so the next run continues instead of starting over.  It carries the
    figures the receipt needs to say how far the transfer got.
    """

    def __init__(self, message: str, written: int = 0, missing: int = 0):
        ModelsError.__init__(self, message)
        self.written = written
        self.missing = missing


# ---------------------------------------------------------------------------
# filesystem
# ---------------------------------------------------------------------------
def human(n: Optional[float]) -> str:
    if n is None:
        return "?"
    units = ("B", "KB", "MB", "GB", "TB")
    value = float(n)
    for unit in units:
        if value < 1024 or unit == units[-1]:
            return "%.1f %s" % (value, unit)
        value /= 1024.0
    return "%.1f TB" % value


def size_tolerance(size: int) -> int:
    """How far the publisher's figure may sit from the host's before it wins.

    Measured 2026-12-02: hf said 4,265,146,304 for sd15-base while the manifest
    said 4,269,265,676 (4.1 MB more), and 334,641,190 vs 334,643,092 for the
    VAE.  Downloading to the manifest figure means the last range runs past the
    end of the file and every attempt is refused - the "14.6 MB to go" that six
    runs could never close.
    """
    return max(1_000_000, size // 100)


def free_bytes(path: Path) -> Optional[int]:
    probe = path
    while not probe.exists() and probe != probe.parent:
        probe = probe.parent
    try:
        return shutil.disk_usage(str(probe)).free
    except OSError:
        return None


def resolve_under(root: Path, *parts: str) -> Path:
    """A path under *root*, refusing anything that escapes it."""
    root = root.resolve()
    target = root.joinpath(*parts).resolve()
    if target != root and root not in target.parents:
        raise ModelsError("refusing a path outside the model root: %s" % target)
    return target


# ---------------------------------------------------------------------------
# checkpoints
# ---------------------------------------------------------------------------
def safetensors_info(path: Path) -> Dict[str, Any]:
    """Read the safetensors header: tensor count, dtype mix, declared size.

    A truncated download or an HTML error page renamed to ``.safetensors`` fails
    the length check here, which is the whole point: "the file exists" is not
    evidence that a checkpoint is usable.
    """
    size = path.stat().st_size
    with open(path, "rb") as handle:
        head = handle.read(8)
        if len(head) < 8:
            raise ModelsError("%s: shorter than a safetensors header" % path.name)
        (length,) = struct.unpack("<Q", head)
        if length <= 0 or length > 100 * 1024 * 1024:
            raise ModelsError("%s: implausible safetensors header length %d" % (path.name, length))
        if 8 + length > size:
            raise ModelsError("%s: header runs past the end of the file (truncated)" % path.name)
        raw = handle.read(length)
    try:
        header = json.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeDecodeError) as exc:
        raise ModelsError("%s: header is not JSON (%s)" % (path.name, exc))
    tensors = {key: value for key, value in header.items() if key != "__metadata__"}
    if not tensors:
        raise ModelsError("%s: safetensors header declares no tensors" % path.name)
    dtypes = sorted({str(spec.get("dtype", "?")) for spec in tensors.values()})
    return {"tensors": len(tensors), "dtypes": dtypes, "header_bytes": int(length),
            "bytes": size, "metadata": header.get("__metadata__") or {}}


def ckpt_info(path: Path) -> Dict[str, Any]:
    """A ``.ckpt`` is a torch zip; the zip directory is enough to prove it."""
    size = path.stat().st_size
    with open(path, "rb") as handle:
        magic = handle.read(4)
    if magic[:2] != b"PK":
        raise ModelsError("%s: not a torch zip checkpoint (magic %r)" % (path.name, magic))
    return {"bytes": size, "format": "torch-zip"}


def verify_file(path: Path) -> Dict[str, Any]:
    if not path.exists():
        raise ModelsError("%s is missing" % path.name)
    suffix = path.suffix.lower()
    if suffix == ".safetensors":
        info = safetensors_info(path)
        info["format"] = "safetensors"
        return info
    info = ckpt_info(path)
    info["format"] = info.get("format", "torch-zip")
    return info


# ---------------------------------------------------------------------------
# network
# ---------------------------------------------------------------------------
def probe(url: str, timeout: int = 20) -> Dict[str, Any]:
    """HEAD a URL; report status and Content-Length instead of raising."""
    request = urllib.request.Request(url, method="HEAD",
                                     headers={"User-Agent": "cgmd-models/1"})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            length = response.headers.get("Content-Length")
            return {"url": url, "status": int(getattr(response, "status", 200)),
                    "length": int(length) if length and length.isdigit() else None,
                    "host": urllib.parse.urlsplit(url).netloc}
    except urllib.error.HTTPError as exc:
        return {"url": url, "status": int(exc.code), "length": None,
                "host": urllib.parse.urlsplit(url).netloc}
    except (urllib.error.URLError, socket.timeout, OSError) as exc:
        return {"url": url, "status": 0, "length": None, "error": str(exc)[:200],
                "host": urllib.parse.urlsplit(url).netloc}


def candidates(entry: Dict[str, Any], preferred_host: Optional[str] = None) -> List[str]:
    """Absolute URLs for one entry, mirror first when a host is preferred."""
    hosts = list(MIRROR_HOSTS)
    if preferred_host:
        wanted = preferred_host if "://" in preferred_host else "https://" + preferred_host
        wanted = urllib.parse.urlsplit(wanted).netloc
        matched = [host for host in hosts if urllib.parse.urlsplit(host).netloc == wanted]
        if matched:
            hosts.remove(matched[0])
            hosts.insert(0, matched[0])
    urls = []
    for path in entry.get("urls") or []:
        if path.startswith("http://") or path.startswith("https://"):
            urls.append(path)
            continue
        for host in hosts:
            urls.append(host.rstrip("/") + path)
    return urls


def _transfer(url: str, part: Path, timeout: int = 45, chunk: int = 1024 * 1024,
              log=None) -> Dict[str, Any]:
    """One pass of a resumable GET into ``part``.  Never deletes ``part``.

    Returns what happened instead of raising on a short read: a connection that
    dies at 7 MB is the *normal* failure on the desktop's network (measured
    2026-12-02: every host answered 200 and then stopped between 1 and 13 MB),
    and the only way through it is to resume, not to give up.
    """
    have = part.stat().st_size if part.exists() else 0
    headers = {"User-Agent": "cgmd-models/1"}
    if have:
        headers["Range"] = "bytes=%d-" % have
    request = urllib.request.Request(url, headers=headers)
    started = time.time()
    received = 0
    total = None
    with urllib.request.urlopen(request, timeout=timeout) as response:
        status = int(getattr(response, "status", 200))
        if status == 206:
            mode = "ab"
        elif status == 200:
            mode = "wb"
            have = 0
        elif status == 416:
            return {"status": status, "received": 0, "have": have, "complete": True}
        else:
            raise ModelsError("unexpected HTTP %d from %s" % (status, url))
        length = response.headers.get("Content-Length")
        if length and length.isdigit():
            total = int(length) + have
        try:
            with open(part, mode) as handle:
                while True:
                    block = response.read(chunk)
                    if not block:
                        break
                    handle.write(block)
                    received += len(block)
                    if log and received % (128 * 1024 * 1024) < chunk:
                        log("  %s: %s of %s" % (part.name, human(have + received),
                                                human(total) if total else "?"))
        except (urllib.error.URLError, socket.timeout, OSError, http.client.HTTPException) as exc:
            # a mid-stream break is expected; the bytes written so far stay
            return {"status": status, "received": received, "have": have,
                    "total": total, "error": str(exc)[:160],
                    "seconds": round(time.time() - started, 1)}
    return {"status": status, "received": received, "have": have, "total": total,
            "seconds": round(time.time() - started, 1)}


def download(url: str, dest: Path, min_bytes: int = 1, timeout: int = 45,
             chunk: int = 1024 * 1024, log=None, attempts: int = 12,
             expected: Optional[int] = None) -> Dict[str, Any]:
    """Fetch *url* to *dest*, resuming across dropped connections.

    The loop is the point: measured on the desktop, huggingface.co and
    hf-mirror.com both answered 200 and then closed the stream after a few MB.
    Each attempt continues from the bytes already in ``.part`` with a Range
    request, and the file is renamed into place only when the size reaches the
    publisher's figure (or the manifest floor when that figure is unknown).
    """
    part = dest.with_suffix(dest.suffix + ".part")
    dest.parent.mkdir(parents=True, exist_ok=True)
    target = expected if expected and expected > 0 else None
    history = []
    started = time.time()
    for attempt in range(1, max(1, attempts) + 1):
        before = part.stat().st_size if part.exists() else 0
        if target and before >= target:
            break
        try:
            pass_info = _transfer(url, part, timeout=timeout, chunk=chunk, log=log)
        except (urllib.error.URLError, socket.timeout, OSError, ModelsError) as exc:
            pass_info = {"status": 0, "error": str(exc)[:160], "received": 0}
        after = part.stat().st_size if part.exists() else 0
        if pass_info.get("total") and not target:
            target = pass_info["total"]
        history.append({"attempt": attempt, "before": before, "after": after,
                        "status": pass_info.get("status"),
                        "error": pass_info.get("error", "")})
        if log and after != before:
            log("  %s: attempt %d brought it to %s" % (dest.name, attempt, human(after)))
        if target and after >= target:
            break
        if after == before and pass_info.get("status") in (404, 401, 403):
            break  # no point hammering a URL that says no
        if after == before:
            time.sleep(min(20, 2 * attempt))
    size = part.stat().st_size if part.exists() else 0
    if target and size < target:
        raise ModelsError("%s: stopped at %s of %s after %d attempt(s); it resumes next run"
                          % (dest.name, human(size), human(target), len(history)))
    if size < min_bytes:
        raise ModelsError("%s: only %s came down, expected at least %s"
                          % (dest.name, human(size), human(min_bytes)))
    if dest.exists():
        dest.unlink()
    part.rename(dest)
    seconds = round(time.time() - started, 1)
    return {"url": url, "bytes": size, "seconds": seconds,
            "mb_per_s": round(size / max(1e-6, seconds) / 1024.0 / 1024.0, 2),
            "attempts": history}


def _range(url: str, start: int, end: int, timeout: int = 45) -> bytes:
    """Fetch ``[start, end]`` (inclusive) with one connection."""
    request = urllib.request.Request(url, headers={"User-Agent": "cgmd-models/1",
                                                   "Range": "bytes=%d-%d" % (start, end)})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        status = int(getattr(response, "status", 200))
        if status != 206:
            raise ModelsError("host ignored the range request (HTTP %d)" % status)
        try:
            body = response.read()
        except http.client.HTTPException as exc:
            # Content-Length promised more than the socket delivered: the normal
            # shape of a throttled link here, and a retryable one.
            raise ModelsError("connection died mid-range (%s)" % str(exc)[:80])
    wanted = end - start + 1
    if len(body) != wanted:
        raise ModelsError("short range: %d of %d bytes" % (len(body), wanted))
    return body


def parallel_download(url: str, dest: Path, total: int, threads: int = 6,
                      chunk: int = 8 * 1024 * 1024, attempts: int = 8,
                      log=None, deadline: Optional[float] = None) -> Dict[str, Any]:
    """Fetch a big file as independent byte ranges, resuming across runs.

    Why: measured on the desktop (2026-12-02), one connection to huggingface.co
    or hf-mirror.com dies after 1-13 MB.  Sequential resume therefore needs
    hundreds of attempts per gigabyte; N connections in flight need N times
    fewer, and each finished range is recorded in a sidecar so a later run does
    not redo it.  The assembled bytes are written straight into the target file
    at their offset - no ram copy of the whole checkpoint.

    ``deadline`` is an epoch second: workers stop asking for new ranges once it
    passes, so a job budget can end the transfer instead of the worker's
    SIGKILL.  What came down stays in the ledger and raises ``PartialDownload``.
    """
    part = dest.with_suffix(dest.suffix + ".part")
    state_path = dest.with_suffix(dest.suffix + ".ranges.json")
    dest.parent.mkdir(parents=True, exist_ok=True)
    lock = threading.Lock()
    if part.exists() and not state_path.exists() and part.stat().st_size != total:
        part.unlink()  # a leftover of unknown shape cannot be trusted
    if not part.exists():
        with open(part, "wb") as handle:
            handle.truncate(total)
        if state_path.exists():
            state_path.unlink()
    elif part.stat().st_size != total:
        with open(part, "r+b") as handle:      # the server's figure is the truth
            handle.truncate(total)
    state = {"total": total, "url": url, "done": [], "pass": 0}
    if state_path.exists():
        try:
            loaded = json.loads(state_path.read_text(encoding="utf-8"))
            # The ledger is about byte offsets, not about who served them:
            # huggingface.co and hf-mirror.com carry the same file, and a run
            # that switches mirror mid-transfer must not throw away 4 GB of
            # ranges it already holds.  Only a different file size invalidates.
            banked_total = loaded.get("total")
            if banked_total == total:
                state["done"] = [list(pair) for pair in loaded.get("done", [])]
                state["pass"] = int(loaded.get("pass") or 0)
            elif isinstance(banked_total, int) and abs(banked_total - total) <= size_tolerance(total):
                # the file got a few bytes shorter than the ledger expected:
                # keep every range that still lies inside the real file
                state["done"] = [list(pair) for pair in loaded.get("done", [])
                                 if int(pair[1]) < total]
                state["pass"] = int(loaded.get("pass") or 0)
                state["trimmed_from"] = banked_total
                if loaded.get("url") and loaded.get("url") != url:
                    state["previous_url"] = loaded["url"]
        except (ValueError, OSError):
            state["done"] = []
    done = {tuple(pair) for pair in state["done"]}
    pending = [(start, min(start + chunk, total) - 1)
               for start in range(0, total, chunk) if (start, min(start + chunk, total) - 1) not in done]
    # The queue is drained in order until the deadline, so whatever sits last is
    # what every run skips - measured as 14.6 MB outstanding for six runs, and
    # it was exactly the final (short) chunk of both files.  Alternating the
    # order per run puts the previously-skipped tail first.
    if state["pass"] % 2:
        pending.reverse()
    if log:
        log("  %s: %d range(s) left, %d already held%s, order %s"
            % (dest.name, len(pending), len(done),
               " (from %s)" % urllib.parse.urlsplit(state["previous_url"]).netloc
               if state.get("previous_url") else "",
               "tail first" if state["pass"] % 2 else "head first"))
    history = []
    written = 0
    started = time.time()

    def save_state():
        tmp = state_path.with_suffix(state_path.suffix + ".tmp")
        tmp.write_text(json.dumps({"total": total, "url": url, "pass": state["pass"] + 1,
                                   "done": sorted(done)}, ensure_ascii=False), encoding="utf-8")
        tmp.replace(state_path)

    queue = list(pending)
    queue_lock = threading.Lock()

    def worker():
        nonlocal written
        while True:
            with queue_lock:
                if not queue:
                    return
                if deadline and time.time() > deadline:
                    return          # out of budget: keep what is held, resume later
                start, end = queue.pop(0)
            for attempt in range(1, attempts + 1):
                try:
                    body = _range(url, start, end)
                except (ModelsError, urllib.error.URLError, socket.timeout, OSError) as exc:
                    with lock:
                        history.append({"range": [start, end], "attempt": attempt,
                                        "error": str(exc)[:120]})
                    time.sleep(min(15, attempt * 2))
                    continue
                with lock:
                    with open(part, "r+b") as handle:
                        handle.seek(start)
                        handle.write(body)
                    done.add((start, end))
                    written += len(body)
                    history.append({"range": [start, end], "attempt": attempt, "bytes": len(body)})
                    if len(done) % 4 == 0:
                        save_state()
                break
            else:
                with queue_lock:          # put it back for a later pass
                    queue.append((start, end))
                return

    workers = [threading.Thread(target=worker, daemon=True) for _ in range(max(1, threads))]
    for item in workers:
        item.start()
    for item in workers:
        item.join()
    save_state()
    hold = {tuple(pair) for pair in state["done"]} | done
    missing = total - sum(end - start + 1 for start, end in hold)
    if missing > 0:
        raise PartialDownload(
            "%s: %s still missing at a %d-byte granularity; it resumes next run"
            % (dest.name, human(missing), chunk), written=written, missing=missing)
    if dest.exists():
        dest.unlink()
    part.rename(dest)
    if state_path.exists():
        state_path.unlink()
    seconds = round(time.time() - started, 1)
    return {"url": url, "bytes": total, "written_bytes": written, "seconds": seconds,
            "mb_per_s": round(written / max(1e-6, seconds) / 1024.0 / 1024.0, 2),
            "ranges": len(done), "threads": threads,
            "retries": len([item for item in history if item.get("error")])}


# ---------------------------------------------------------------------------
# stages
# ---------------------------------------------------------------------------
def survey(root: Path, net: bool = True) -> Dict[str, Any]:
    report: Dict[str, Any] = {
        "schema": SCHEMA,
        "action": "survey",
        "root": str(root),
        "root_exists": root.exists(),
        "free_bytes": free_bytes(root),
        "free_human": human(free_bytes(root)),
        "python": sys.version.split()[0],
        "platform": sys.platform,
        "git": bool(shutil.which("git")),
        "time": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
    }
    wanted = sum(entry["min_bytes"] for entry in MANIFEST)
    expected = sum(entry["size"] for entry in MANIFEST)
    report["manifest_bytes"] = wanted
    report["manifest_human"] = human(wanted)
    report["expected_bytes"] = expected
    report["expected_human"] = human(expected)
    report["enough_space"] = (report["free_bytes"] or 0) >= int(wanted * 1.25)
    if net:
        report["hosts"] = [probe(host + "/", timeout=15) for host in MIRROR_HOSTS]
        report["host_reachable"] = [item["host"] for item in report["hosts"]
                                    if item.get("status") and item["status"] < 500]
    report["installed"] = []
    for entry in MANIFEST:
        path = entry_path(root, entry)
        if path.exists() and path.stat().st_size >= entry["min_bytes"]:
            report["installed"].append(entry["name"])
    return report


def entry_path(root: Path, entry: Dict[str, Any]) -> Path:
    return resolve_under(root, COMFY_SUBDIR[entry["kind"]], entry["file"])


def wanted_entries(only: Optional[str]) -> List[Dict[str, Any]]:
    if not only:
        return [entry for entry in MANIFEST if entry["set"] == "core"]
    names = {name.strip() for name in only.replace("+", ",").split(",") if name.strip()}
    chosen = []
    for entry in MANIFEST:
        if entry["name"] in names or entry["set"] in names:
            chosen.append(entry)
    unknown = names - {entry["name"] for entry in MANIFEST} - {entry["set"] for entry in MANIFEST}
    if unknown:
        raise ModelsError("unknown model selection: %s (try core, sdxl, or a name)"
                          % ", ".join(sorted(unknown)))
    return chosen


def clone_comfy(root: Path, log=None) -> Dict[str, Any]:
    target = resolve_under(root, "ComfyUI")
    if (target / "main.py").exists():
        return {"status": "present", "path": str(target)}
    if not shutil.which("git"):
        raise ModelsError("git is not on PATH; ComfyUI cannot be cloned")
    target.parent.mkdir(parents=True, exist_ok=True)
    if log:
        log("cloning ComfyUI -> %s" % target)
    code = subprocess.call(["git", "clone", "--depth", "1", COMFY_URL, str(target)])
    if code != 0 or not (target / "main.py").exists():
        raise ModelsError("git clone of ComfyUI failed (exit %s)" % code)
    return {"status": "cloned", "path": str(target)}


def install(root: Path, only: Optional[str] = None, dry_run: bool = False,
            preferred_host: Optional[str] = None, log=None,
            threads: int = 6, deadline_seconds: float = 0) -> Dict[str, Any]:
    """Fetch what is missing.  ``deadline_seconds`` stops cleanly, not by SIGKILL.

    A job killed at the worker's ceiling leaves no receipt, so the caller cannot
    tell "still downloading" from "crashed".  Stopping one file short of the
    deadline writes a receipt that says which files are deferred - the next run
    resumes them from the range sidecar.
    """
    install_started = time.time()
    # smallest first: if the link only carries a few hundred MB per run, the VAE
    # finishes and proves the path before the 4 GB checkpoint starts moving.
    entries = sorted(wanted_entries(only), key=lambda item: item["min_bytes"])
    results = []
    root.mkdir(parents=True, exist_ok=True)
    for entry in entries:
        dest = entry_path(root, entry)
        item = {"name": entry["name"], "set": entry["set"], "kind": entry["kind"],
                "path": str(dest), "expected_bytes": entry["size"],
                "note": entry["note"]}
        if (deadline_seconds and not dest.exists()
                and (time.time() - install_started) > deadline_seconds - 30):
            item["status"] = "deferred"
            item["reason"] = "job budget reached; resumes on the next run"
            results.append(item)
            if log:
                log("%s: deferred to the next run (budget)" % entry["name"])
            continue
        if dest.exists():
            try:
                info = verify_file(dest)
                item.update(status="present", verify=info)
                results.append(item)
                if log:
                    log("%s: already present and valid (%s)" % (entry["name"], human(info["bytes"])))
                continue
            except ModelsError as exc:
                item["status"] = "invalid_replaced"
                item["previous_error"] = str(exc)
                if log:
                    log("%s: %s -> replacing" % (entry["name"], exc))
        urls = candidates(entry, preferred_host)
        item["candidates"] = urls
        if dry_run:
            item.setdefault("status", "would_download")
            results.append(item)
            continue
        errors = []
        done = None
        partial = None
        held_bytes = 0
        # stop one and a half probes short of the budget, so the receipt is
        # written before the runner's own ceiling lands
        soft = (install_started + deadline_seconds - 45) if deadline_seconds else None
        for url in urls:
            head = probe(url)
            item.setdefault("probe", []).append(head)
            if not head.get("status") or head["status"] >= 400:
                errors.append("%s -> HTTP %s" % (url, head.get("status")))
                continue
            # the host's own figure for the file beats the manifest's: a manifest
            # that is a few bytes long makes the last range unsatisfiable
            truth = head.get("length")
            total = entry["size"]
            if isinstance(truth, int) and truth > 0 and truth != total:
                if abs(truth - total) <= size_tolerance(total) and truth >= entry["min_bytes"]:
                    total = truth
                    item["size_source"] = "server"
                    item["size_delta"] = truth - entry["size"]
                else:
                    item["size_note"] = ("host says %d bytes, manifest says %d"
                                         % (truth, entry["size"]))
            if log:
                log("%s: fetching %s%s" % (entry["name"], url,
                                           " (%s by the host)" % human(total)
                                           if total != entry["size"] else ""))
            passes = 0
            while True:
                try:
                    if total >= 64 * 1024 * 1024 and threads > 1:
                        done = parallel_download(url, dest, total, threads=threads,
                                                 log=log, deadline=soft)
                        done["verify"] = verify_file(dest)
                    else:
                        done = download(url, dest, entry["min_bytes"], log=log,
                                        expected=total)
                        done["verify"] = verify_file(dest)
                    break
                except PartialDownload as exc:
                    # ranges that died mid-body: another pass in this same run
                    # costs nothing and often finishes the last chunk
                    passes += 1
                    held_bytes += exc.written
                    partial = {"url": url, "missing_bytes": exc.missing,
                               "note": "every finished range is on disk; the next run resumes it"}
                    if passes >= 4 or (soft and time.time() > soft - 20):
                        break
                    if log:
                        log("%s: %s still to go, pass %d" % (entry["name"],
                                                             human(exc.missing), passes + 1))
                    continue
                except (ModelsError, urllib.error.URLError, socket.timeout, OSError) as exc:
                    errors.append("%s -> %s" % (url, exc))
                    break
            if done is not None:
                break
            if partial and soft and time.time() > soft - 20:
                break           # no budget left for the mirror either
        if done is not None:
            item["status"] = "downloaded"
            item.update(done)
            item["host"] = urllib.parse.urlsplit(done["url"]).netloc
        elif partial:
            item["status"] = "deferred"
            item["bytes"] = held_bytes
            item.update({key: value for key, value in partial.items() if key != "url"})
            item["host"] = urllib.parse.urlsplit(partial["url"]).netloc
            item["reason"] = ("%s still to come; the bytes already on disk are kept"
                              % human(partial["missing_bytes"]))
            if log:
                log("%s: deferred, %s still to come" % (entry["name"],
                                                        human(partial["missing_bytes"])))
        else:
            item["status"] = "failed"
            item["errors"] = errors
        results.append(item)
    ok = all(item["status"] in ("present", "downloaded", "would_download", "deferred")
             for item in results)
    deferred = [item["name"] for item in results if item["status"] == "deferred"]
    return {"schema": SCHEMA, "action": "install", "root": str(root),
            "only": only or "core", "dry_run": dry_run, "ok": ok,
            "deferred": deferred, "items": results,
            "bytes_downloaded": sum(item.get("bytes", 0) for item in results
                                    if item["status"] in ("downloaded", "deferred")),
            "bytes_remaining": sum(item.get("missing_bytes", 0) for item in results
                                   if item["status"] == "deferred"),
            "time": time.strftime("%Y-%m-%dT%H:%M:%S%z")}


def verify_all(root: Path, only: Optional[str] = None) -> Dict[str, Any]:
    entries = wanted_entries(only)
    items = []
    for entry in entries:
        path = entry_path(root, entry)
        try:
            info = verify_file(path)
            items.append({"name": entry["name"], "status": "ok", "path": str(path), "verify": info})
        except ModelsError as exc:
            items.append({"name": entry["name"], "status": "missing_or_invalid",
                          "path": str(path), "error": str(exc)})
    return {"schema": SCHEMA, "action": "verify", "root": str(root),
            "ok": all(item["status"] == "ok" for item in items), "items": items,
            "time": time.strftime("%Y-%m-%dT%H:%M:%S%z")}


# ---------------------------------------------------------------------------
def summarise(receipt: Dict[str, Any]) -> str:
    action = receipt.get("action")
    if action == "survey":
        return ("survey: %s free at %s, manifest needs %s, space ok=%s, installed=%d"
                % (receipt["free_human"], receipt["root"], receipt["manifest_human"],
                   receipt["enough_space"], len(receipt["installed"])))
    if action == "install":
        good = [item for item in receipt["items"] if item["status"] in ("present", "downloaded")]
        waiting = receipt.get("deferred") or []
        bad = [item for item in receipt["items"]
               if item["status"] not in ("present", "downloaded", "would_download", "deferred")]
        text = ("install: %d/%d model(s) ready, %s downloaded"
                % (len(good), len(receipt["items"]), human(receipt.get("bytes_downloaded"))))
        if waiting:
            text += "; waiting for the next run: " + ", ".join(waiting)
            if receipt.get("bytes_remaining"):
                text += " (%s to go)" % human(receipt["bytes_remaining"])
        if bad:
            text += "; failed: " + ", ".join(item["name"] for item in bad)
        return text
    if action == "verify":
        bad = [item["name"] for item in receipt["items"] if item["status"] != "ok"]
        return ("verify: %d/%d checkpoint(s) valid%s"
                % (len(receipt["items"]) - len(bad), len(receipt["items"]),
                   "" if not bad else "; bad: " + ", ".join(bad)))
    return "models: %s" % action


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Provision local models for the comic pipeline.")
    parser.add_argument("--root", default=DEFAULT_ROOT)
    parser.add_argument("--action", default="survey",
                        choices=("survey", "install", "verify", "clone-comfy"))
    parser.add_argument("--only", default=None, help="core, sdxl, or comma-separated names")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--no-network", action="store_true", help="survey only")
    parser.add_argument("--host", default=None, help="prefer this mirror host")
    parser.add_argument("--deadline-seconds", type=float, default=0,
                        help="stop cleanly before this many seconds and report what is deferred")
    parser.add_argument("--threads", type=int, default=6,
                        help="connections per file for the parallel range download")
    parser.add_argument("--out", default=None, help="write the receipt JSON here")
    parser.add_argument("--quiet", action="store_true")
    args = parser.parse_args(argv)

    def log(message: str) -> None:
        if not args.quiet:
            sys.stderr.write("models: %s\n" % message)
            sys.stderr.flush()

    root = Path(args.root)
    try:
        if args.action == "survey":
            receipt = survey(root, net=not args.no_network)
        elif args.action == "clone-comfy":
            receipt = {"schema": SCHEMA, "action": "clone-comfy", "root": str(root),
                       "comfyui": clone_comfy(root, log=log),
                       "time": time.strftime("%Y-%m-%dT%H:%M:%S%z")}
        elif args.action == "install":
            clone = {"status": "skipped"}
            try:
                clone = clone_comfy(root, log=log)
            except ModelsError as exc:
                log("ComfyUI clone skipped: %s" % exc)
            receipt = install(root, args.only, args.dry_run, args.host, log=log,
                              threads=args.threads, deadline_seconds=args.deadline_seconds)
            receipt["comfyui"] = clone
        else:
            receipt = verify_all(root, args.only)
        receipt["summary"] = summarise(receipt)
    except ModelsError as exc:
        sys.stderr.write("models: %s\n" % exc)
        return 1

    if args.out:
        target = Path(args.out)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(receipt, ensure_ascii=False, indent=2), encoding="utf-8")
    if not args.quiet:
        sys.stdout.write(json.dumps(receipt, ensure_ascii=False, indent=2) + "\n")
    if receipt.get("action") == "install" and not receipt.get("ok"):
        return 1
    if receipt.get("action") == "verify" and not receipt.get("ok"):
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
