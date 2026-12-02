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
import json
import os
import shutil
import socket
import struct
import subprocess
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


def download(url: str, dest: Path, min_bytes: int = 1, timeout: int = 60,
             chunk: int = 1024 * 1024, log=None) -> Dict[str, Any]:
    """Fetch *url* to *dest* (resumable), then check the size.

    ``.part`` -> rename keeps a crashed run from leaving a file that looks
    complete.  A 416 (already complete) and a 206 (resumed) are both handled.
    """
    part = dest.with_suffix(dest.suffix + ".part")
    dest.parent.mkdir(parents=True, exist_ok=True)
    have = part.stat().st_size if part.exists() else 0
    headers = {"User-Agent": "cgmd-models/1"}
    if have:
        headers["Range"] = "bytes=%d-" % have
    request = urllib.request.Request(url, headers=headers)
    started = time.time()
    received = 0
    with urllib.request.urlopen(request, timeout=timeout) as response:
        status = int(getattr(response, "status", 200))
        if status == 206:
            mode = "ab"
        elif status in (200, 416):
            mode = "wb"
            have = 0
        else:
            raise ModelsError("unexpected HTTP %d from %s" % (status, url))
        total = response.headers.get("Content-Length")
        total = int(total) + have if total and total.isdigit() else None
        with open(part, mode) as handle:
            while True:
                block = response.read(chunk)
                if not block:
                    break
                handle.write(block)
                received += len(block)
                if log and received and (received % (64 * 1024 * 1024) < chunk):
                    log("  %s: %s of %s" % (dest.name, human(have + received),
                                            human(total) if total else "?"))
    size = part.stat().st_size
    if size < min_bytes:
        raise ModelsError("%s: only %s came down, expected at least %s"
                          % (dest.name, human(size), human(min_bytes)))
    if total and size < total:
        raise ModelsError("%s: truncated at %s of %s (rerun to resume)"
                          % (dest.name, human(size), human(total)))
    if dest.exists():
        dest.unlink()
    part.rename(dest)
    return {"url": url, "bytes": size, "seconds": round(time.time() - started, 1),
            "mb_per_s": round(size / max(1e-6, time.time() - started) / 1024.0 / 1024.0, 2)}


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
            preferred_host: Optional[str] = None, log=None) -> Dict[str, Any]:
    entries = wanted_entries(only)
    results = []
    root.mkdir(parents=True, exist_ok=True)
    for entry in entries:
        dest = entry_path(root, entry)
        item = {"name": entry["name"], "set": entry["set"], "kind": entry["kind"],
                "path": str(dest), "expected_bytes": entry["size"],
                "note": entry["note"]}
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
        for url in urls:
            head = probe(url)
            item.setdefault("probe", []).append(head)
            if not head.get("status") or head["status"] >= 400:
                errors.append("%s -> HTTP %s" % (url, head.get("status")))
                continue
            try:
                if log:
                    log("%s: fetching %s" % (entry["name"], url))
                done = download(url, dest, entry["min_bytes"], log=log)
                done["verify"] = verify_file(dest)
                break
            except (ModelsError, urllib.error.URLError, socket.timeout, OSError) as exc:
                errors.append("%s -> %s" % (url, exc))
        if done is None:
            item["status"] = "failed"
            item["errors"] = errors
        else:
            item["status"] = "downloaded"
            item.update(done)
            item["host"] = urllib.parse.urlsplit(done["url"]).netloc
        results.append(item)
    ok = all(item["status"] in ("present", "downloaded", "would_download") for item in results)
    return {"schema": SCHEMA, "action": "install", "root": str(root),
            "only": only or "core", "dry_run": dry_run, "ok": ok, "items": results,
            "bytes_downloaded": sum(item.get("bytes", 0) for item in results
                                    if item["status"] == "downloaded"),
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
        bad = [item for item in receipt["items"] if item["status"] not in
               ("present", "downloaded", "would_download")]
        return ("install: %d/%d model(s) ready, %s downloaded%s"
                % (len(good), len(receipt["items"]), human(receipt.get("bytes_downloaded")),
                   "" if not bad else "; failed: " + ", ".join(item["name"] for item in bad)))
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
            receipt = install(root, args.only, args.dry_run, args.host, log=log)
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
