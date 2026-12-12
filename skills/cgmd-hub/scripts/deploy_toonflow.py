#!/usr/bin/env python3
"""Deploy Toonflow (the 23k-star AI 短剧/漫剧 studio) on the workstation.

This script does one thing: it takes a Windows box with git and Python and ends
with Toonflow answering on http://127.0.0.1:3000, without a single human
keystroke.  It is what the `toonflow` job kind runs on DESKTOP-IEUDGS5.

Every stage is skippable and resumable through a state file, because `bun
install` on a cold machine can outlast one dispatch window: a run that stops
early writes a receipt with `deferred`, and the next run continues from the
stage it reached.

Contract (the same one deploy_video.py keeps):

* no shell: the only programs started are `git`, `bun` and (on first use) the
  in-repo bun archive.  Every argument is built here, never taken from a job.
* nothing large lands in the checkout: repo, tools, logs and data all live under
  the apps root (F:\\apps\\Toonflow) and the work root.
* a port that answers is not proof: the page is checked for Toonflow before the
  receipt says `ok`, so another program on 3000 can never be passed off as ours.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
import zipfile
from pathlib import Path
from typing import Any, Dict, List, Optional

sys.path.insert(0, str(Path(__file__).resolve().parent))
import deploy_models as models                               # noqa: E402

SCHEMA = "cgmd.toonflow.v1"
REPO_URL = "https://github.com/HBAI-Ltd/Toonflow-app.git"
BUN_VERSION = "1.4.5"
BUN_URL = ("https://github.com/oven-sh/bun/releases/download/bun-v%s/"
           "bun-windows-x64.zip" % BUN_VERSION)
PORT = 3000
DEFAULT_APPS = "F:/apps/Toonflow"
DEFAULT_WORK = "F:/cgmd/toonflow"

# what "already done" looks like on disk, one marker per stage
MARKERS = {
    "repo": "package.json",
    "deps": "node_modules",
    "build": "build/server/index.js",
}


class ToonflowError(Exception):
    """A stage failed in a way the next run cannot fix by itself."""


# ---------------------------------------------------------------------------
# small helpers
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
        tail = (err.strip().splitlines() or [""])[-1][:220]
        log("  exit %s: %s" % (code, tail))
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


def probe_page(port: int = PORT, timeout: int = 20) -> Dict[str, Any]:
    """GET the root page and say whether it is Toonflow, with the evidence."""
    url = "http://127.0.0.1:%d/" % port
    request = urllib.request.Request(url, headers={"User-Agent": "cgmd-toonflow/1"})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            body = response.read(400_000).decode("utf-8", "replace")
            status = int(getattr(response, "status", 200))
    except urllib.error.HTTPError as exc:
        return {"url": url, "status": int(exc.code), "is_toonflow": False,
                "title": "", "evidence": "HTTP %s" % exc.code}
    except (urllib.error.URLError, OSError) as exc:
        return {"url": url, "status": 0, "is_toonflow": False, "title": "",
                "evidence": "not answering: %s" % exc}
    title = ""
    lowered = body.lower()
    start = lowered.find("<title>")
    if start >= 0:
        title = body[start + 7:lowered.find("</title>", start)].strip()[:120]
    # the app ships its name in the document; a stray server on 3000 will not
    return {"url": url, "status": status, "title": title,
            "is_toonflow": "toonflow" in lowered and status == 200,
            "evidence": (title or body.strip()[:120] or "empty body")}


def state_file(work: Path) -> Path:
    return work / "toonflow-state.json"


def load_state(work: Path) -> Dict[str, Any]:
    try:
        return json.loads(state_file(work).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def save_state(work: Path, state: Dict[str, Any]) -> None:
    work.mkdir(parents=True, exist_ok=True)
    state_file(work).write_text(json.dumps(state, indent=1), encoding="utf-8")


def expired(deadline: Optional[float]) -> bool:
    return deadline is not None and time.time() >= deadline


def _item(name: str, status: str, **extra) -> Dict[str, Any]:
    item = {"name": name, "status": status}
    item.update(extra)
    return item


# ---------------------------------------------------------------------------
# layout
# ---------------------------------------------------------------------------
def layout(apps: Path, work: Path) -> Dict[str, Path]:
    return {
        "repo": apps / "repo",
        "tools": apps / "tools",
        "logs": apps / "logs",
        "data": apps / "data",
        "work": work,
        "bun": apps / "tools" / "bun.exe",
        "zip": work / "bun-windows-x64.zip",
        "server_log": apps / "logs" / ("server-%s.log" % time.strftime("%Y%m%d-%H%M%S")),
    }


def find_bun(apps: Path) -> Optional[Path]:
    """The bun we installed, else one already on PATH."""
    local = apps / "tools" / "bun.exe"
    if local.exists():
        return local
    found = shutil.which("bun")
    return Path(found) if found else None


def bun_version(bun: Path) -> Optional[str]:
    done = _run([bun, "--version"], timeout=60)
    if done["exit_code"] != 0:
        return None
    line = (done["stdout_tail"] or [""])[-1].strip()
    return line or None


# ---------------------------------------------------------------------------
# stages
# ---------------------------------------------------------------------------
def install_bun(apps: Path, work: Path, log=None, deadline: Optional[float] = None) -> Dict[str, Any]:
    """Fetch the pinned bun for windows-x64; skip when it is already here."""
    bun = apps / "tools" / "bun.exe"
    if bun.exists():
        version = bun_version(bun)
        return _item("bun", "present", version=version, path=str(bun))
    apps.mkdir(parents=True, exist_ok=True)
    (apps / "tools").mkdir(parents=True, exist_ok=True)
    work.mkdir(parents=True, exist_ok=True)
    archive = work / "bun-windows-x64.zip"
    if not archive.exists() or archive.stat().st_size == 0:
        head = models.probe(BUN_URL)
        total = head.get("length") or 0
        if head.get("status") != 200 or not total:
            return _item("bun", "failed", url=BUN_URL,
                         errors=["%s -> HTTP %s" % (BUN_URL, head.get("status"))])
        if expired(deadline):
            return _item("bun", "deferred", url=BUN_URL, missing_bytes=total)
        models.parallel_download(BUN_URL, archive, total, threads=4, log=log,
                                 deadline=deadline)
    if expired(deadline):
        return _item("bun", "deferred", url=BUN_URL,
                     missing_bytes=max(0, archive.stat().st_size if archive.exists() else 0))
    try:
        with zipfile.ZipFile(archive) as bundle:
            member = next((name for name in bundle.namelist()
                           if name.replace("\\", "/").endswith("bun.exe")), None)
            if member is None:
                return _item("bun", "failed", errors=["bun.exe is not in the archive"])
            with bundle.open(member) as source, open(bun, "wb") as target:
                shutil.copyfileobj(source, target)
    except (OSError, zipfile.BadZipFile) as exc:
        return _item("bun", "failed", errors=["%s: %s" % (type(exc).__name__, exc)])
    version = bun_version(bun)
    if not version:
        return _item("bun", "failed", path=str(bun),
                     errors=["the extracted bun does not answer --version"])
    if log:
        log("bun %s installed at %s" % (version, bun))
    return _item("bun", "downloaded", version=version, path=str(bun),
                 bytes=archive.stat().st_size)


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
        # a clone that died halfway: keep the objects, finish the checkout
        done = _run([git, "-C", str(repo), "fetch", "--depth", "1", "origin"], timeout=1800, log=log)
        if done["exit_code"] == 0:
            _run([git, "-C", str(repo), "reset", "--hard", "FETCH_HEAD"], timeout=600, log=log)
            if (repo / MARKERS["repo"]).exists():
                return _item("repo", "downloaded", path=str(repo), resumed=True)
        shutil.rmtree(repo, ignore_errors=True)
    done = _run([git, "clone", "--depth", "1", REPO_URL, str(repo)], timeout=3600, log=log)
    if done["exit_code"] != 0 or not (repo / MARKERS["repo"]).exists():
        return _item("repo", "failed", path=str(repo),
                     errors=done["stderr_tail"][-3:] or ["clone produced no package.json"],
                     seconds=done["seconds"])
    return _item("repo", "downloaded", path=str(repo), seconds=done["seconds"])


def install_deps(apps: Path, bun: Path, log=None, deadline: Optional[float] = None) -> Dict[str, Any]:
    repo = apps / "repo"
    if (repo / MARKERS["deps"]).exists():
        return _item("deps", "present", path=str(repo / MARKERS["deps"]))
    if expired(deadline):
        return _item("deps", "deferred", reason="no budget left for bun install")
    done = _run([bun, "install", "--frozen-lockfile"], cwd=repo,
                timeout=max(300, int((deadline - time.time()) if deadline else 3600)), log=log)
    if done["exit_code"] != 0 or not (repo / MARKERS["deps"]).exists():
        return _item("deps", "failed", errors=done["stderr_tail"][-4:],
                     seconds=done["seconds"])
    return _item("deps", "downloaded", seconds=done["seconds"])


def build_server(apps: Path, bun: Path, log=None, deadline: Optional[float] = None) -> Dict[str, Any]:
    repo = apps / "repo"
    if (repo / MARKERS["build"]).exists():
        return _item("build", "present", path=str(repo / MARKERS["build"]))
    if expired(deadline):
        return _item("build", "deferred", reason="no budget left for build:server")
    done = _run([bun, "run", "build:server"], cwd=repo,
                timeout=max(300, int((deadline - time.time()) if deadline else 3600)), log=log)
    if done["exit_code"] != 0:
        return _item("build", "failed", errors=done["stderr_tail"][-4:],
                     seconds=done["seconds"])
    present = (repo / MARKERS["build"]).exists()
    return _item("build", "downloaded" if present else "failed", seconds=done["seconds"],
                 path=str(repo / MARKERS["build"]) if present else "",
                 errors=[] if present else ["build exited 0 but %s is missing" % MARKERS["build"]])


def start_server(apps: Path, work: Path, bun: Path, log=None,
                 wait: int = 180) -> Dict[str, Any]:
    """Start Toonflow detached and wait for the page; never adopts a stranger."""
    paths = layout(apps, work)
    log_path = paths["server_log"]
    log_path.parent.mkdir(parents=True, exist_ok=True)
    if port_open():
        page = probe_page()
        if page["is_toonflow"]:
            return _item("server", "present", port=PORT, title=page["title"],
                         pid=(load_state(paths["work"]).get("pid") or 0))
        return _item("server", "failed", port=PORT, probe=page,
                     errors=["port %d is taken by something that is not Toonflow: %s"
                             % (PORT, page["evidence"])])
    repo = apps / "repo"
    if not (repo / MARKERS["build"]).exists():
        return _item("server", "failed", errors=["the server is not built yet"])
    handle = open(log_path, "ab")
    flags = 0
    if os.name == "nt":
        flags = 0x00000008 | 0x00000200 | 0x08000000     # detached | new group | no window
    try:
        process = subprocess.Popen([str(bun), "run", "start:server"], cwd=str(repo),
                                   stdout=handle, stderr=subprocess.STDOUT,
                                   stdin=subprocess.DEVNULL, creationflags=flags,
                                   start_new_session=(os.name != "nt"), close_fds=True)
    except OSError as exc:
        return _item("server", "failed", errors=["%s: %s" % (type(exc).__name__, exc)])
    state = load_state(paths["work"])
    state.update(pid=process.pid, log=str(log_path), started=time.strftime("%Y-%m-%dT%H:%M:%S"))
    save_state(paths["work"], state)
    if log:
        log("started Toonflow as pid %d, log %s" % (process.pid, log_path))
    deadline = time.time() + wait
    page: Dict[str, Any] = {}
    while time.time() < deadline:
        time.sleep(3)
        if port_open():
            page = probe_page()
            if page["is_toonflow"]:
                return _item("server", "downloaded", port=PORT, pid=process.pid,
                             title=page["title"], log=str(log_path),
                             seconds=round(wait - (deadline - time.time()), 1))
        elif process.poll() is not None:
            tail = (log_path.read_text(encoding="utf-8", errors="replace").splitlines())[-8:]
            return _item("server", "failed", pid=process.pid, log=str(log_path),
                         errors=["the server exited early"] + tail)
    return _item("server", "deferred", port=PORT, pid=process.pid, log=str(log_path),
                 reason="not answering yet; the next run probes again")


# ---------------------------------------------------------------------------
# actions
# ---------------------------------------------------------------------------
def survey(apps: Path, work: Path) -> Dict[str, Any]:
    bun = find_bun(apps)
    repo = apps / "repo"
    state = load_state(work)
    facts = {
        "bun": bun_version(bun) if bun else None,
        "bun_path": str(bun) if bun else "",
        "repo": (repo / MARKERS["repo"]).exists(),
        "deps": (repo / MARKERS["deps"]).exists(),
        "build": (repo / MARKERS["build"]).exists(),
        "port_open": port_open(),
        "page": probe_page() if port_open() else None,
        "free_gb": (lambda free: round(free / 1e9, 1) if free else None)(
            models.free_bytes(apps)),
        "pid": state.get("pid"),
    }
    bits = ["bun %s" % (facts["bun"] or "missing"),
            "repo " + ("yes" if facts["repo"] else "no"),
            "deps " + ("yes" if facts["deps"] else "no"),
            "build " + ("yes" if facts["build"] else "no")]
    if facts["port_open"]:
        page = facts["page"] or {}
        bits.append("port %d %s" % (PORT, "Toonflow" if page.get("is_toonflow")
                                    else "taken by %r" % (page.get("evidence") or "?")))
    else:
        bits.append("port %d closed" % PORT)
    if facts["free_gb"] is not None:
        bits.append("%.1f GB free" % facts["free_gb"])
    return {"schema": SCHEMA, "action": "survey", "apps": str(apps), "work": str(work),
            "facts": facts, "ok": True, "summary": "toonflow survey: " + ", ".join(bits)}


def install(apps: Path, work: Path, deadline: Optional[float] = None, log=None) -> Dict[str, Any]:
    items: List[Dict[str, Any]] = []
    bun_item = install_bun(apps, work, log=log, deadline=deadline)
    items.append(bun_item)
    bun = find_bun(apps)
    if bun_item["status"] in ("failed", "deferred") or not bun:
        return _install_receipt(apps, items)
    items.append(ensure_repo(apps, log=log, deadline=deadline))
    if items[-1]["status"] in ("failed", "deferred"):
        return _install_receipt(apps, items)
    items.append(install_deps(apps, bun, log=log, deadline=deadline))
    if items[-1]["status"] in ("failed", "deferred"):
        return _install_receipt(apps, items)
    items.append(build_server(apps, bun, log=log, deadline=deadline))
    return _install_receipt(apps, items)


def _install_receipt(apps: Path, items: List[Dict[str, Any]]) -> Dict[str, Any]:
    waiting = [item["name"] for item in items if item["status"] == "deferred"]
    ready = [item["name"] for item in items if item["status"] in ("present", "downloaded")]
    text = "install: %d/%d step(s) ready" % (len(ready), len(items))
    if waiting:
        text += "; waiting for the next run: " + ", ".join(waiting)
    failed = [item["name"] for item in items if item["status"] == "failed"]
    if failed:
        text += "; failed: " + ", ".join(failed)
    return {"schema": SCHEMA, "action": "install", "apps": str(apps), "items": items,
            "ok": not failed, "deferred": waiting, "ready": ready, "summary": text}


def start(apps: Path, work: Path, log=None) -> Dict[str, Any]:
    bun = find_bun(apps)
    if not bun:
        raise ToonflowError("bun is not installed (run the install action first)")
    if not (apps / "repo" / MARKERS["build"]).exists():
        raise ToonflowError("the server is not built (run the install action first)")
    item = start_server(apps, work, bun, log=log)
    ok = item["status"] in ("present", "downloaded")
    summary = "start: port %d %s" % (PORT, "serving Toonflow" if ok else item["status"])
    if item.get("title"):
        summary += " (%s)" % item["title"]
    return {"schema": SCHEMA, "action": "start", "apps": str(apps), "ok": ok,
            "items": [item], "port": PORT, "url": "http://127.0.0.1:%d/" % PORT,
            "summary": summary}


def summarise(receipt: Dict[str, Any]) -> str:
    return str(receipt.get("summary") or "")


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="install and start Toonflow")
    parser.add_argument("--action", default="auto",
                        choices=["auto", "survey", "install", "start"])
    parser.add_argument("--apps", default="", help="app root (F:/apps/Toonflow)")
    parser.add_argument("--work", default="", help="scratch dir for the bun archive")
    parser.add_argument("--out", default="", help="write the JSON receipt here")
    parser.add_argument("--deadline-seconds", type=float, default=0)
    parser.add_argument("--quiet", action="store_true")
    args = parser.parse_args(argv)

    def log(message: str) -> None:
        if not args.quiet:
            sys.stderr.write(message + "\n")

    apps = Path(args.apps or os.environ.get("CGMD_TOONFLOW_APPS", DEFAULT_APPS))
    work = Path(args.work or os.environ.get("CGMD_TOONFLOW_WORK", DEFAULT_WORK))
    deadline = (time.time() + args.deadline_seconds) if args.deadline_seconds else None
    receipt: Dict[str, Any] = {"schema": SCHEMA, "action": args.action,
                               "apps": str(apps), "work": str(work), "stages": []}
    try:
        if args.action in ("auto", "survey"):
            receipt["stages"].append(survey(apps, work))
        if args.action in ("auto", "install"):
            receipt["stages"].append(install(apps, work, deadline=deadline, log=log))
        if args.action == "auto":
            last = receipt["stages"][-1]
            receipt["ok"] = bool(last.get("ok"))
            receipt["deferred"] = last.get("deferred") or []
            if receipt["ok"] and not receipt["deferred"]:
                receipt["stages"].append(start(apps, work, log=log))
                receipt["ok"] = bool(receipt["stages"][-1].get("ok"))
        elif args.action == "install":
            receipt = dict(receipt["stages"][-1], stages=receipt["stages"])
        elif args.action == "start":
            receipt = dict(start(apps, work, log=log), stages=receipt["stages"])
    except Exception as exc:                             # noqa: BLE001 - any crash
        error = str(exc) if isinstance(exc, ToonflowError) \
            else "%s: %s" % (type(exc).__name__, exc)
        receipt = {"schema": SCHEMA, "action": args.action, "apps": str(apps),
                   "work": str(work), "stages": receipt.get("stages", []), "ok": False,
                   "error": error,
                   "summary": "toonflow %s -> fail: %s" % (args.action, error)}
        if args.out:
            Path(args.out).write_text(json.dumps(receipt, indent=1), encoding="utf-8")
        log(receipt["summary"])
        return 1
    receipt.setdefault("ok", True)
    receipt.setdefault("summary", "toonflow %s -> ok" % args.action)
    text = json.dumps(receipt, indent=1)
    if args.out:
        Path(args.out).write_text(text, encoding="utf-8")
    else:
        sys.stdout.write(text + "\n")
    log(receipt["summary"])
    return 0 if receipt.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
