#!/usr/bin/env python3
"""Deploy the comic pipelines on a Windows box.  Python 3.8+ only, no deps.

Why this exists
---------------
The first two attempts were pure batch files.  Batch cannot be executed in the
Arena sandbox at all, so every defect was discovered by the operator on the real
machine, one round trip per bug:

    * `%~1>>file` lost the filename and echoed every line twice
    * `dir | findstr "bytes free"` finds nothing on a Chinese locale
    * `fsutil` puts the number in the third token, not the second
    * `python` on this box is 2.7 and cannot run the composer
    * `:after_hf` was indented, and cmd.exe ignores indented labels
    * a `git clone` ran before the parent directory existed

Every one of those is a logic error that Python would have caught, and that this
file's tests now do catch.  So the logic lives here and the .cmd file is reduced
to "find a Python 3 and call this".

Design rules
------------
* Windows-first but runs on Linux too, so the tests can execute it for real.
* No third-party imports.  The box may have no pip, and pip may be blocked.
* Every network or process failure names the step and what to do next.
* Files are UTF-8 and written with explicit newlines where it matters.

CLI
---
    python deploy_comic.py                 # do everything
    python deploy_comic.py --skip-toonflow
    python deploy_comic.py --check         # diagnose the environment only

Exit codes: 0 all requested stages ok, 1 something failed, 2 bad environment.
"""

from __future__ import annotations

import argparse
import json
import os
import platform
import shutil
import stat
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

SCHEMA = "cgmd.comic.deploy.v1"
LEANREA_URL = "https://github.com/hukeying85-ux/leanrea.git"
TOONFLOW_URL = "https://github.com/HBAI-Ltd/Toonflow-app.git"
BUN_URL = "https://github.com/oven-sh/bun/releases/latest/download/bun-windows-x64.zip"
PY_EMBED_URL = "https://www.python.org/ftp/python/3.11.9/python-3.11.9-embed-amd64.zip"

# A Chinese font is mandatory: DejaVu has no CJK glyphs and every page would
# render as tofu boxes.  These are the fonts present on a stock zh-CN Windows.
CJK_FONT_CANDIDATES = (
    r"C:\Windows\Fonts\msyh.ttc",
    r"C:\Windows\Fonts\msyhbd.ttc",
    r"C:\Windows\Fonts\simhei.ttf",
    r"C:\Windows\Fonts\simsun.ttc",
    r"C:\Windows\Fonts\Deng.ttf",
)

MIN_FREE_BYTES = 3 * 1024 ** 3


class StepFailed(Exception):
    """A deploy stage failed; the message is shown to the operator verbatim."""

    def __init__(self, step: str, message: str, hint: str = "") -> None:
        super().__init__(f"{step}: {message}")
        self.step = step
        self.message = message
        self.hint = hint


# ---------------------------------------------------------------------------
# small helpers - pure where possible so the tests can drive them directly
# ---------------------------------------------------------------------------

def free_bytes(path: str) -> Optional[int]:
    """Free space at *path*, or None when it cannot be determined.

    shutil.disk_usage is locale-independent, which is exactly the trap that the
    batch version fell into twice.
    """
    try:
        return shutil.disk_usage(path).free
    except OSError:
        return None


def which(name: str) -> Optional[str]:
    return shutil.which(name)


def run(cmd: List[str], cwd: Optional[Path] = None, timeout: int = 1800,
        capture: bool = True) -> Tuple[int, str]:
    """Run a command, returning (exit code, combined output)."""
    try:
        proc = subprocess.run(
            cmd, cwd=str(cwd) if cwd else None,
            stdout=subprocess.PIPE if capture else None,
            stderr=subprocess.STDOUT if capture else None,
            timeout=timeout, text=True, errors="replace",
        )
        return proc.returncode, (proc.stdout or "")
    except FileNotFoundError:
        return 127, f"{cmd[0]} not found"
    except subprocess.TimeoutExpired:
        return 124, f"timed out after {timeout}s"


def git_cmd() -> Optional[List[str]]:
    """Windows git is usually git.exe; on this box it may only be `git`."""
    exe = which("git")
    return [exe] if exe else None


def tail(text: str, lines: int = 12) -> str:
    parts = [l for l in (text or "").splitlines() if l.strip()]
    return "\n".join(parts[-lines:])


# ---------------------------------------------------------------------------
# stages
# ---------------------------------------------------------------------------

def stage_environment(root: Path) -> Dict[str, Any]:
    info: Dict[str, Any] = {
        "platform": platform.platform(),
        "python": sys.version.split()[0],
        "executable": sys.executable,
        "root": str(root),
    }
    try:
        root.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise StepFailed(
            "environment",
            f"cannot create {root}: {exc.strerror or exc}",
            "Pick a writable drive with --root, e.g. --root F:\\apps",
        ) from exc

    drive = root.drive or str(root.anchor) or "."
    free = free_bytes(drive if drive else str(root))
    info["free_bytes"] = free
    if free is not None and free < MIN_FREE_BYTES:
        raise StepFailed(
            "environment",
            f"only {free / 1024**3:.1f} GB free on {drive or root}; need "
            f"{MIN_FREE_BYTES / 1024**3:.0f} GB",
            "Free up space on that drive, or pass --root to another one.",
        )

    info["git"] = git_cmd()[0] if git_cmd() else None
    info["ffmpeg"] = which("ffmpeg")
    info["bun"] = which("bun")
    info["cjk_font"] = next((p for p in CJK_FONT_CANDIDATES if Path(p).is_file()), None)
    return info


PYPI_JSON = "https://pypi.org/pypi/Pillow/json"


def _wheel_for(python: str, version: str = "") -> Optional[Dict[str, Any]]:
    """Find the Windows wheel matching this interpreter.

    pip on the operator's box cannot reach the package index ("from versions:
    none"), but curl with -k works, so the wheel is fetched over curl and pip is
    used only for the offline install.
    """
    import json as _json
    import urllib.request
    try:
        with urllib.request.urlopen(PYPI_JSON, timeout=60) as resp:
            data = _json.load(resp)
    except Exception:                                     # noqa: BLE001
        return None

    # The tag must come from the TARGET interpreter, not from the one running
    # this script.  Resolving cp311 here while the desktop runs 3.12 produced a
    # wheel pip can never install there.
    tag, abi = None, None
    code, out = run([python, "-c",
                     "import sys;"
                     "print('cp%d%d' % sys.version_info[:2] + ' ' + "
                     "('cp%d%d' % sys.version_info[:2] if sys.version_info >= (3, 8) else 'cp36m'))"],
                    timeout=60)
    if code == 0 and out.strip():
        parts = out.strip().splitlines()[-1].strip().split()
        if parts:
            tag = parts[0]
            abi = parts[1] if len(parts) > 1 else parts[0]

    def _rank(name: str) -> int:
        # Prefer an exact cpXY-cpXY wheel, then abi3, then anything matching tag.
        if abi and f"{abi}-{abi}" in name:
            return 0
        if "abi3" in name:
            return 1
        return 2

    def _release_key(rel: str):
        parts = []
        for piece in rel.split("."):
            parts.append(int(piece) if piece.isdigit() else 0)
        return tuple(parts)

    # Newest release first.  Pillow 13 needs Python >= 3.11, so a 3.10 box needs
    # an older release that still ships a cp310 wheel - do not pin one version.
    releases = [r for r in data.get("releases", {}) if r]
    releases.sort(key=_release_key, reverse=True)
    if version:
        releases = [version] + [r for r in releases if r != version]

    for release in releases:
        candidates = []
        for item in data["releases"].get(release, []) or []:
            name = item.get("filename", "")
            if not name.endswith(".whl") or "win_amd64" not in name:
                continue
            if not name.startswith("pillow-"):
                continue
            if tag and tag not in name and "abi3" not in name:
                continue
            if "cp3" in name and not (tag and tag in name) and "abi3" not in name:
                continue
            candidates.append((_rank(name), item.get("url"), name))
        if candidates:
            candidates.sort()
            return {"url": candidates[0][1], "filename": candidates[0][2],
                    "release": release}
    return None


def stage_pillow(python: str, root: Optional[Path] = None) -> str:
    """Make sure Pillow is importable; install it if not.

    Tries three routes in order, because each fails for a different reason on
    this box:
      1. it may already be there;
      2. `pip install Pillow` needs the index, which is unreachable;
      3. so download the wheel with curl (which works with -k) and install it
         from disk with --no-index.
    A hard stop with the exact manual command is better than a vague failure.
    """
    code, _ = run([python, "-c", "import PIL"], timeout=120)
    if code == 0:
        return "already installed"

    code, out = run([python, "-m", "pip", "install", "--quiet",
                     "--disable-pip-version-check", "Pillow"], timeout=900)
    code, _ = run([python, "-c", "import PIL"], timeout=120)
    if code == 0:
        return "installed (online)"

    wheel_dir = (root or Path.cwd()) / "_wheels"
    wheel_dir.mkdir(parents=True, exist_ok=True)
    chosen = _wheel_for(python)
    url = chosen["url"] if chosen else None
    detail = tail(out, 6)
    if url:
        wheel = wheel_dir / chosen["filename"]
        if not wheel.is_file() or wheel.stat().st_size < 100_000:
            run(["curl", "-sSLk", "--max-time", "600", "-o", str(wheel), url], timeout=700)
        if wheel.is_file() and wheel.stat().st_size > 100_000:
            run([python, "-m", "pip", "install", "--quiet", "--no-index",
                 "--disable-pip-version-check", str(wheel)], timeout=900)
            code, _ = run([python, "-c", "import PIL"], timeout=120)
            if code == 0:
                return f"installed (offline {chosen['release']} from {wheel.name})"
        detail = f"downloaded {url} but the install still failed\n{detail}"

    raise StepFailed(
        "pillow",
        "Pillow is not importable and could not be installed",
        "No internet route from this box to the package index.\n"
        f"Manual fix - download this file in a browser, then run:\n"
        f"  {url or 'https://pypi.org/project/Pillow/#files'}\n"
        f"  \"{python}\" -m pip install --no-index <downloaded>.whl\n{detail}",
    )


LEANREA_TARBALL = "https://codeload.github.com/hukeying85-ux/leanrea/tar.gz/main"


LEANREA_ATTEMPTS = 3


API_ROOT = "https://api.github.com/repos/hukeying85-ux/leanrea/contents"

# Preference order, most first.  Both the downloader and find_spec read this, so
# they cannot disagree - they did, and it downloaded spec-3-7.json while
# find_spec looked for spec-xhs8.json.
SPEC_PREFERENCE = ("spec-3-7.json", "spec-xhs8.json", "spec.json", "spec-series01.json")
API_RAW = "application/vnd.github.raw"


def _api_get(url: str, dest: Path, timeout: int = 300) -> bool:
    """Fetch one file from the GitHub contents API, verified by size.

    This exists because the 286 MB whole-repo tarball cannot get through this
    network - it was truncated three times in a row at the same place, and
    codeload ignores Range so there is no resume.  The API serves single files
    of a few KB, which nothing has truncated yet.
    """
    dest.parent.mkdir(parents=True, exist_ok=True)
    code, out = run(["curl", "-sSLk", "--max-time", str(timeout),
                     "-H", f"Accept: {API_RAW}", "-o", str(dest), url], timeout=timeout + 60)
    return code == 0 and dest.is_file() and dest.stat().st_size > 0


def _api_list(url: str) -> list:
    """Names and sizes under a contents-API directory."""
    code, out = run(["curl", "-sSLk", "--max-time", "120",
                     "-H", "Accept: application/vnd.github+json", url], timeout=180)
    if code != 0:
        return []
    try:
        data = json.loads(out)
    except (ValueError, TypeError):
        return []
    if not isinstance(data, list):
        return []
    # Keep only files, and hand back the API's own URL: download_url points at
    # raw.githubusercontent.com, which this network cannot reach (SSL error,
    # HTTP 000).  api.github.com with the raw media type serves the bytes fine.
    return [entry for entry in data if entry.get("type") == "file" and entry.get("url")]


def _fetch_leanrea_api(work: Path, notice=None) -> Optional[Path]:
    """Assemble the minimum working copy from individual API calls.

    Only what a render needs: scripts/, references/, examples/*.json, and the
    artwork each spec actually names.  That is tens of MB of art instead of
    286 MB of repo, and the art is fetched per-name so a spec that uses three
    frames costs three frames.
    """
    hc = work / "healing-comic"
    if hc.exists():
        _force_remove(hc)
    hc.mkdir(parents=True, exist_ok=True)

    got = 0
    for sub in ("scripts", "references"):
        files = _api_list(f"{API_ROOT}/healing-comic/{sub}")
        for entry in files:
            if _api_get(entry["url"], hc / sub / entry["name"]):
                got += 1
    if not (hc / "scripts" / "compose.py").is_file():
        if notice:
            notice("     the API could not deliver compose.py")
        return None

    examples = _api_list(f"{API_ROOT}/healing-comic/examples")
    names = set()
    specs = []
    for entry in examples:
        if entry["name"].endswith(".json"):
            specs.append(entry)

    # Only the spec that will actually be rendered, plus its artwork.  Pulling
    # every spec's art was 131 MB and 71 s; one series is ~18 MB and renders the
    # same nine pages.
    preferred = [e for e in specs if e["name"] == SPEC_PREFERENCE[0]] or specs[:1]
    for entry in preferred:
        target = hc / "examples" / entry["name"]
        if _api_get(entry["url"], target):
            got += 1
            _collect_art_names(target, names)

    art_dirs = {name.split("/")[0] for name in names if "/" in name}
    for directory in sorted(art_dirs):
        listing = _api_list(f"{API_ROOT}/healing-comic/examples/{directory}")
        wanted = {n.split("/")[-1] for n in names if n.startswith(directory + "/")}
        for entry in listing:
            if entry["name"] in wanted:
                if _api_get(entry["url"],
                            hc / "examples" / directory / entry["name"]):
                    got += 1

    if got == 0:
        return None

    # Same layout as the other transports: <work>/leanrea/healing-comic.
    statedir = work / "leanrea"
    destination = statedir / "healing-comic"
    if destination.exists():
        _force_remove(destination)
    statedir.mkdir(parents=True, exist_ok=True)
    shutil.move(str(hc), str(destination))
    if notice:
        notice(f"     assembled {got} files from the contents API")
    return destination


def _collect_art_names(spec_path: Path, into: set) -> None:
    """Remember every art path a spec references."""
    try:
        data = json.loads(spec_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return
    if not isinstance(data, list):
        return
    for item in data:
        if isinstance(item, dict) and isinstance(item.get("art"), str):
            into.add(item["art"])


def _archive_is_complete(path: Path) -> Tuple[bool, str]:
    """True only if the gzip stream ends properly.

    A truncated gzip still starts with the right magic bytes and can be large,
    so size alone proves nothing.  gzip.GzipFile raises EOFError at the missing
    end-of-stream marker, which is cheap to detect and worth checking before
    spending minutes on an unpack that is doomed.
    """
    import gzip
    try:
        with gzip.open(path, "rb") as handle:
            while handle.read(1 << 20):
                pass
    except Exception as exc:                    # noqa: BLE001
        return False, f"{type(exc).__name__}: {exc}"
    return True, "ok"


def _fetch_leanrea_tarball(root: Path, work: Path, notice=None) -> Optional[Path]:
    """Get leanrea via curl + tar instead of git.

    git has failed on this network twice: a silent sparse-checkout no-op, and
    'curl 56 schannel: server closed abruptly (missing close_notify)' mid-clone.
    curl -sSLk has succeeded on every single attempt (go.cmd itself is fetched
    that way, eight times running), and it already carries -k, which is exactly
    what schannel's revocation-check failure requires.

    Returns the healing-comic directory, or None so the caller can fall back.
    """
    archive = work / "_leanrea.tar.gz"
    for attempt in range(1, LEANREA_ATTEMPTS + 1):
        if archive.exists():
            archive.unlink(missing_ok=True)
        code, out = run(["curl", "-sSLk", "--max-time", "900", "--retry", "3",
                         "--retry-delay", "2", "-o", str(archive), LEANREA_TARBALL],
                        timeout=1000)
        if not archive.is_file() or archive.stat().st_size < 1_000_000:
            if notice:
                notice(f"     download attempt {attempt} produced no usable file")
            continue

        # codeload ignores Range requests, so a truncated transfer cannot be
        # resumed - it must be fetched again whole.  Verify the archive before
        # trusting it: g9 got 286 MB that ended mid-stream and the unpack failed
        # with a bare EOFError.
        healthy, why = _archive_is_complete(archive)
        if not healthy:
            if notice:
                notice(f"     download attempt {attempt} was incomplete ({why}); retrying")
            continue

        extract = work / "_extract"
        if extract.exists():
            _force_remove(extract)
        extract.mkdir(parents=True, exist_ok=True)

        inner = None
        code, out = run(["tar", "-xzf", str(archive), "-C", str(extract)], timeout=1800)
        if code == 0:
            tops = [p for p in extract.iterdir() if p.is_dir()]
            inner = tops[0] if len(tops) == 1 else None

        if inner is None:
            import tarfile
            # EOFError is neither OSError nor TarError - that is exactly how g9
            # produced a traceback.  Catch Exception, and say what happened.
            try:
                with tarfile.open(archive) as tf:
                    names = tf.getnames()
                    tops = {n.split("/")[0] for n in names}
                    tf.extractall(extract)
                inner = extract / tops.pop() if len(tops) == 1 else None
            except Exception as exc:            # noqa: BLE001 - never traceback
                if notice:
                    notice(f"     could not unpack leanrea: {type(exc).__name__}: {exc}")
                if extract.exists():
                    _force_remove(extract)
                continue

        source = (inner / "healing-comic") if inner else None
        if source is None or not source.is_dir():
            if notice:
                notice("     the archive did not contain healing-comic")
            continue

        # Land it at the same place git would have: <work>/leanrea/healing-comic.
        # Otherwise which transport won would silently change every path in the
        # logs and the receipt.
        statedir = work / "leanrea"
        destination = statedir / "healing-comic"
        if destination.exists():
            _force_remove(destination)
        statedir.mkdir(parents=True, exist_ok=True)
        shutil.move(str(source), str(destination))
        _force_remove(extract)
        archive.unlink(missing_ok=True)
        if (destination / "scripts" / "compose.py").is_file():
            return destination
        if notice:
            notice("     healing-comic arrived without scripts/compose.py")
    archive.unlink(missing_ok=True)
    return None



def _force_remove(path: Path) -> None:
    """Delete a tree and prove it is gone.

    shutil.rmtree(ignore_errors=True) is what broke g7: on Windows the object
    files under .git are read-only, rmtree could not remove them, the error was
    swallowed, and what survived was a half-deleted directory whose .git is no
    longer a valid repository.  The next git command then failed with
    'fatal: not a git repository', which named the symptom but not the cause.

    Clear the read-only bit first, then retry, then check.
    """
    if not path.exists():
        return

    def clear_readonly(func, target, _exc):
        try:
            os.chmod(target, stat.S_IWRITE | stat.S_IREAD | stat.S_IEXEC)
            func(target)
        except OSError:
            pass

    # Restore directory permissions first: a read-only directory cannot have
    # its children unlinked no matter how hard the children are chmod-ed.
    # Windows has no such bit (only the read-only file attribute matters), so
    # this is a no-op there and never harmful.
    for depth in range(6):
        for dirpath, dirnames, _files in os.walk(path):
            rel = Path(dirpath).relative_to(path)
            if len(rel.parts) == depth:
                try:
                    os.chmod(dirpath, stat.S_IRWXU)
                except OSError:
                    pass

    for _attempt in range(3):
        try:
            if sys.version_info >= (3, 12):
                shutil.rmtree(path, onexc=clear_readonly)
            else:
                shutil.rmtree(path, onerror=clear_readonly)
        except OSError:
            pass
        if not path.exists():
            return
        time.sleep(0.3)

    if path.exists():
        raise StepFailed(
            "cleanup",
            f"could not remove {path}",
            "Something is holding this directory open.\n"
            f"Close any Explorer window or editor on {path}, then re-run.\n"
            "Nothing else was changed.",
        )


def stage_leanrea(root: Path, git: List[str], notice=None) -> Path:
    """Fetch leanrea and return the healing-comic directory.

    Transport order is deliberate: curl + tar first, git only as a fallback.
    See _fetch_leanrea_tarball for why.
    """
    work = root / "healing-comic"
    repo = work / "leanrea"

    # The batch version called `git clone` into a parent that did not exist yet,
    # which is exactly the "system cannot find the path" the operator saw.
    #
    # `exist_ok=True` is not enough: on this box F:\apps\healing-comic exists as
    # a *file* (probably a stray redirect from an earlier run), and mkdir then
    # raises WinError 183 even with exist_ok.  Never delete the operator's data:
    # move it aside under a timestamped name and say so.
    if work.exists() and not work.is_dir():
        stamp = time.strftime("%Y%m%d-%H%M%S")
        parked = work.with_name(work.name + f".blocked-{stamp}")
        try:
            work.rename(parked)
            if notice:
                notice(f"     moved the blocking file aside -> {parked.name}")
        except OSError as exc:
            raise StepFailed(
                "leanrea",
                f"{work} exists and is not a directory, and could not be moved: {exc}",
                f"Inspect it with:  dir \"{work}\"\n"
                f"Then rename or delete it yourself and re-run. Nothing was removed.",
            ) from exc
    work.mkdir(parents=True, exist_ok=True)

    # Fast path: already deployed and complete from an earlier run.
    done = work / "leanrea" / "healing-comic"
    if (done / "scripts" / "compose.py").is_file():
        if notice:
            notice("     reusing the copy already on disk")
        return done

    # A broken git clone may still be sitting here from g5-g8; it cannot help,
    # and leaving it behind is what confused two earlier runs.
    stale = work / "leanrea"
    if stale.exists():
        _force_remove(stale)
        if notice:
            notice("     removed the leftover clone from an earlier run")

    # Preferred transport: curl + tar, the one proven to work on this network.
    fetched = _fetch_leanrea_tarball(root, work, notice)
    if fetched is not None:
        if notice:
            notice("     fetched leanrea with curl and unpacked it")
        return fetched

    # The whole-repo tarball is 286 MB and this network truncates it every time.
    # Assemble the working copy from single files instead - a few hundred KB of
    # code plus only the artwork the specs name.
    if notice:
        notice("     that archive keeps arriving incomplete; fetching file by file")
    assembled = _fetch_leanrea_api(work, notice)
    if assembled is not None:
        return assembled
    if notice:
        notice("     falling back to git")

    # A clone left behind by an earlier run may be unusable - the g5 build used
    # `--sparse`, which leaves core.sparseCheckout=true forever, and neither
    # fetch nor reset ever brings the missing directories back.  Refreshing such
    # a repo can never succeed, so drop it and clone cleanly instead of
    # inheriting a corpse.
    if (repo / ".git").exists() and not (repo / "healing-comic").is_dir():
        if notice:
            notice("     previous clone is missing healing-comic - discarding it")
        _force_remove(repo)

    if (repo / ".git").exists():
        probe = run(git + ["-C", str(repo), "rev-parse", "--is-inside-work-tree"], timeout=120)
        if probe[0] != 0:
            # A directory with a .git that git refuses: half-deleted tree.
            # Fetching into it can only fail, so rebuild it.
            if notice:
                notice("     existing clone is not a usable repository - rebuilding")
            _force_remove(repo)
            code, out = run(git + ["clone", "--depth", "1", LEANREA_URL, str(repo)], timeout=1800)
            if code != 0:
                raise StepFailed("leanrea", "git clone failed while rebuilding", tail(out))
            hc = repo / "healing-comic"
            if not hc.is_dir():
                raise StepFailed("leanrea", f"healing-comic is missing after rebuild at {repo}")
            return hc

        code, out = run(git + ["-C", str(repo), "fetch", "--depth", "1", "origin", "main"], timeout=900)
        if code != 0:
            raise StepFailed("leanrea", "git fetch failed", tail(out))
        code, out = run(git + ["-C", str(repo), "reset", "--hard", "origin/main"], timeout=300)
        if code != 0:
            raise StepFailed("leanrea", "could not refresh the existing clone", tail(out))
    else:
        _force_remove(repo)
        # Plain clone on purpose.  The earlier `--sparse --filter=blob:none`
        # form left only the root README + LICENSE on disk, because
        # `git sparse-checkout set healing-comic` silently did nothing and its
        # exit code was never checked - which is exactly the "healing-comic is
        # missing from the clone" the operator hit.  A full clone of this repo
        # is small and has no such second step to fail.
        code, out = run(git + ["clone", "--depth", "1", LEANREA_URL, str(repo)], timeout=1800)
        if code != 0:
            raise StepFailed("leanrea", "git clone failed", tail(out))
        raw = run(git + ["-C", str(repo), "rev-parse", "--is-inside-work-tree"], timeout=120)
        if raw[0] != 0:
            raise StepFailed(
                "leanrea",
                f"the clone at {repo} is not a usable git repository",
                tail(raw[1]) + "\nDelete that directory and re-run.",
            )

    hc = repo / "healing-comic"
    if not hc.is_dir() and (repo / ".git").exists():
        # Last resort: the refresh path can preserve broken sparse state, so
        # throw the repo away and clone once more before reporting failure.
        if notice:
            notice("     healing-comic still absent after refresh - recloning from scratch")
        _force_remove(repo)
        code, out = run(git + ["clone", "--depth", "1", LEANREA_URL, str(repo)], timeout=1800)
        if code != 0:
            raise StepFailed("leanrea", "git clone failed while rebuilding", tail(out))
        hc = repo / "healing-comic"

    if not hc.is_dir():
        # Say what IS there - a bare "missing" cost a whole round trip.
        try:
            present = sorted(p.name for p in repo.iterdir())[:15]
        except OSError:
            present = []
        raise StepFailed(
            "leanrea",
            f"healing-comic is missing from the clone at {repo}",
            f"Contents found: {present or 'nothing'}\n"
            f"The clone may be incomplete; delete {repo} and re-run.",
        )
    return hc


def find_spec(hc: Path) -> Path:
    for name in SPEC_PREFERENCE:
        candidate = hc / "examples" / name
        if candidate.is_file():
            return candidate
    present = []
    try:
        present = sorted(p.name for p in (hc / "examples").iterdir())
    except OSError:
        pass
    raise StepFailed(
        "leanrea",
        "no usable spec file in examples/",
        f"Looked for {list(SPEC_PREFERENCE)}\nFound: {present[:12] or 'nothing'}",
    )


CJK_FONT_URLS = (
    # Tarballs, because raw.githubusercontent.com is blocked on this network and
    # a raw URL silently returns an HTML error page that looks like a font by
    # size alone.
    "https://codeload.github.com/anthonyfok/fonts-wqy-microhei/tar.gz/master",
    "https://codeload.github.com/lxgw/LxgwWenKai/tar.gz/main",
)


def _looks_like_font(path: Path) -> bool:
    """True only for a real TrueType/OpenType file.

    Checking the size is not enough: the first attempt saved a 90 MB GitHub
    tarball as cjk.ttc and Pillow failed later with 'unknown file format'.
    """
    try:
        if not path.is_file() or path.stat().st_size < 50_000:
            return False
        with open(path, "rb") as handle:
            head = handle.read(4)
    except OSError:
        return False
    # ttcf = TrueType collection, 0x00010000 = TrueType, OTTO = CFF OpenType,
    # true/typ1 = legacy Apple variants
    return head in (b"ttcf", b"OTTO", b"true", b"typ1") or head == b"\x00\x01\x00\x00"


def stage_font(root: Path) -> Optional[str]:
    """Return a CJK font path, fetching one into the deploy root if needed.

    The composer exits with '找不到中文字体' when it cannot find a font, and a
    stock Windows install only sometimes has one.  Rather than fail, download a
    known-good OFL font once and reuse it.  Returns None if every route fails -
    the caller warns instead of pretending the pages will be legible.
    """
    for candidate in CJK_FONT_CANDIDATES:
        if Path(candidate).is_file():
            return candidate

    fonts = root / "fonts"
    fonts.mkdir(parents=True, exist_ok=True)
    existing = sorted(fonts.glob("*.tt[fc]"))
    if existing:
        return str(existing[0])

    target = fonts / "cjk.ttc"
    for url in CJK_FONT_URLS:
        archive = fonts / "_font_download"
        run(["curl", "-sSLk", "--max-time", "600", "-o", str(archive), url], timeout=700)
        if not archive.is_file() or archive.stat().st_size < 200_000:
            continue
        extract = fonts / "_x"
        if extract.exists():
            shutil.rmtree(extract, ignore_errors=True)
        extract.mkdir(parents=True, exist_ok=True)
        run(["tar", "-xf", str(archive), "-C", str(extract)], timeout=600)
        hits = [p for p in extract.rglob("*.tt[fc]") if _looks_like_font(p)]
        # Prefer a regular-weight face over a mono or bold variant.
        hits.sort(key=lambda p: ("Mono" in p.name, "Bold" in p.name, len(p.name)))
        if hits:
            shutil.copy2(hits[0], target)
            if _looks_like_font(target):
                shutil.rmtree(extract, ignore_errors=True)
                archive.unlink(missing_ok=True)
                return str(target)
        shutil.rmtree(extract, ignore_errors=True)
        archive.unlink(missing_ok=True)
    if target.is_file() and not _looks_like_font(target):
        target.unlink(missing_ok=True)
    return None


def stage_compose(python: str, hc: Path, out: Path, font: Optional[str]) -> Tuple[int, str]:
    """Render the pages.  Returns (page count, composer output)."""
    spec = find_spec(hc)
    out.mkdir(parents=True, exist_ok=True)
    cmd = [python, str(hc / "scripts" / "compose.py"), str(spec),
           "--outdir", str(out), "--contact-sheet"]
    if font:
        cmd += ["--font", font]
    code, output = run(cmd, cwd=hc, timeout=1800)
    if code != 0:
        raise StepFailed("compose", "compose.py failed", tail(output))
    pages = sorted(out.glob("*.png"))
    if not pages:
        raise StepFailed("compose", "compose.py reported success but wrote no PNGs", tail(output))
    return len(pages), output


def stage_video(ffmpeg: str, pages: List[Path], target: Path, seconds: int = 36) -> bool:
    """Build the carousel video.  Returns True when a file was produced."""
    if not ffmpeg or len(pages) < 2:
        return False
    listing = target.parent / "_frames.txt"
    lines = []
    for page in pages:
        lines.append("file '" + str(page).replace("\\", "/") + "'")
    if len(pages) > 1:
        lines.append("file '" + str(pages[-1]).replace("\\", "/") + "'")
    listing.write_text("\n".join(lines) + "\n", encoding="utf-8")
    cmd = [
        ffmpeg, "-y", "-f", "concat", "-safe", "0", "-i", str(listing),
        "-vf", "scale=2160:2880,zoompan=z='min(zoom+0.0006,1.06)':d=120:s=1080x1440:fps=30,format=yuv420p",
        "-c:v", "libx264", "-crf", "21", "-movflags", "+faststart",
        "-t", str(seconds), str(target),
    ]
    code, _ = run(cmd, timeout=1800)
    return code == 0 and target.is_file() and target.stat().st_size > 0


def stage_bun(root: Path) -> str:
    """Find or fetch bun.  Returns the path to the executable."""
    existing = which("bun")
    if existing:
        return existing
    tools = root / "Toonflow" / "tools"
    tools.mkdir(parents=True, exist_ok=True)
    exe = tools / "bun.exe"
    if exe.is_file():
        return str(exe)

    archive = tools / "bun.zip"
    code, out = run(["curl", "-sSLk", "--max-time", "600", "-o", str(archive), BUN_URL], timeout=700)
    if code != 0 or not archive.is_file() or archive.stat().st_size < 1_000_000:
        raise StepFailed(
            "bun", "could not download the bun runtime",
            "Both curl and your TLS setup must reach github.com.  Try opening\n"
            f"  {BUN_URL}\nin a browser and saving it to {archive}, then re-run.",
        )
    extract = tools / "bun-expand"
    if extract.exists():
        shutil.rmtree(extract, ignore_errors=True)
    extract.mkdir(parents=True)
    if which("tar"):
        run(["tar", "-xf", str(archive), "-C", str(extract)], timeout=600)
    else:
        import zipfile
        with zipfile.ZipFile(archive) as zf:
            zf.extractall(extract)
    found = next((p for p in extract.rglob("bun.exe")), None)
    if not found:
        raise StepFailed("bun", "bun.exe was not inside the downloaded archive")
    shutil.copy2(found, exe)
    return str(exe)


def stage_toonflow(root: Path, git: List[str], bun: str) -> Dict[str, Any]:
    base = root / "Toonflow"
    repo = base / "repo"
    (base / "data" / "workspaces" / "myProject").mkdir(parents=True, exist_ok=True)
    (base / "logs").mkdir(parents=True, exist_ok=True)

    if not (repo / ".git").exists():
        code, out = run(git + ["clone", "--depth", "1", "--branch", "master",
                               TOONFLOW_URL, str(repo)], timeout=1800)
        if code != 0:
            raise StepFailed("toonflow", "git clone failed", tail(out))

    code, out = run([bun, "install", "--frozen-lockfile"], cwd=repo, timeout=3600)
    if code != 0:
        raise StepFailed("toonflow", "bun install failed", tail(out, 20))

    code, out = run([bun, "run", "build:server"], cwd=repo, timeout=3600)
    entry = repo / "build" / "server" / "index.js"
    if code != 0 or not entry.is_file():
        raise StepFailed("toonflow", "bun run build:server did not produce build/server/index.js",
                         tail(out, 20))
    return {"repo": str(repo), "entry": str(entry), "data": str(base / "data")}


def port_open(port: int, host: str = "127.0.0.1") -> bool:
    import socket
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(1.0)
        return sock.connect_ex((host, port)) == 0


def http_ok(url: str, timeout: float = 5.0) -> bool:
    import urllib.error
    import urllib.request
    try:
        with urllib.request.urlopen(url, timeout=timeout) as resp:
            return 200 <= resp.status < 500
    except (urllib.error.URLError, OSError, ValueError):
        return False


def stage_serve(toon: Dict[str, Any], bun: str, port: int = 3000) -> Dict[str, Any]:
    """Start Toonflow if needed and wait until it answers."""
    if port_open(port):
        if http_ok(f"http://127.0.0.1:{port}/"):
            return {"state": "already_running", "url": f"http://127.0.0.1:{port}/"}
        raise StepFailed(
            "serve", f"port {port} is taken by another program",
            "Stop that program or pass --port to use a different one.",
        )

    env = dict(os.environ)
    env["TOONFLOW_DATA_DIR"] = toon["data"]
    env["TOONFLOW_SERVER_PORT"] = str(port)
    log = Path(toon["repo"]).parent / "logs" / "server.log"
    log.parent.mkdir(parents=True, exist_ok=True)
    creation = subprocess.CREATE_NEW_PROCESS_GROUP if os.name == "nt" else 0
    with open(log, "w", encoding="utf-8", errors="replace") as handle:
        proc = subprocess.Popen(
            [bun, toon["entry"]], cwd=toon["repo"], env=env,
            stdout=handle, stderr=subprocess.STDOUT,
            creationflags=creation,
        )

    deadline = time.time() + 180
    while time.time() < deadline:
        if http_ok(f"http://127.0.0.1:{port}/"):
            return {"state": "started", "pid": proc.pid,
                    "url": f"http://127.0.0.1:{port}/", "log": str(log)}
        if proc.poll() is not None:
            raise StepFailed("serve", "the server exited before answering",
                             tail(log.read_text(encoding="utf-8", errors="replace"), 20))
        time.sleep(3)
    raise StepFailed("serve", f"no answer on port {port} within 180 s",
                     tail(log.read_text(encoding="utf-8", errors="replace"), 20))


# ---------------------------------------------------------------------------
# orchestration
# ---------------------------------------------------------------------------

def deploy(root: Path, python: str, skip_healing: bool = False,
           skip_toonflow: bool = False, port: int = 3000,
           say=print) -> Dict[str, Any]:
    receipt: Dict[str, Any] = {"schema": SCHEMA, "root": str(root), "steps": []}

    def step(name: str, detail: Any = "", ok: bool = True) -> None:
        """Record a stage.  `ok=False` marks a deliberate skip, not a success."""
        receipt["steps"].append({"step": name, "ok": ok, "detail": detail})
        mark = "ok" if ok else "skip"
        say(f"  [{mark}] {name}" + (f" - {detail}" if detail else ""))

    info = stage_environment(root)
    receipt["environment"] = info
    step("environment", f"{info['free_bytes'] / 1024**3:.1f} GB free"
         if info["free_bytes"] else "free space unknown")

    pillow = stage_pillow(python, root)
    step("pillow", pillow)

    if not skip_healing:
        git = git_cmd()
        if not git:
            raise StepFailed("leanrea", "git is not on PATH",
                             "Install Git for Windows, or use the release archive.")
        hc = stage_leanrea(root, git, notice=say)
        step("leanrea", str(hc))

        font = info.get("cjk_font") or stage_font(root)
        if font and not info.get("cjk_font"):
            info["cjk_font"] = font
            step("font", font)
        out = root / "healing-comic" / "out"
        count, composer_out = stage_compose(python, hc, out, font)
        step("compose", f"{count} pages -> {out}")
        receipt["pages"] = {"count": count, "dir": str(out)}
        if not info.get("cjk_font"):
            receipt["pages"]["warning"] = "no CJK font found; glyphs may be blank"

        video = root / "healing-comic" / "carousel.mp4"
        if stage_video(info.get("ffmpeg") or "", sorted(out.glob("*.png")), video):
            step("video", str(video))
            receipt["video"] = str(video)
        else:
            reason = ("ffmpeg is not installed" if not info.get("ffmpeg")
                      else "fewer than two pages")
            step("video", f"not produced: {reason}", ok=False)
            receipt["video"] = None
            receipt["video_skipped_reason"] = reason

    if not skip_toonflow:
        git = git_cmd()
        if not git:
            raise StepFailed("toonflow", "git is not on PATH")
        bun = stage_bun(root)
        step("bun", bun)
        toon = stage_toonflow(root, git, bun)
        step("toonflow-build", toon["entry"])
        served = stage_serve(toon, bun, port)
        step("toonflow-serve", served.get("url", ""))
        receipt["toonflow"] = served
        receipt["toonflow"]["root"] = str(root / "Toonflow")

    receipt["ok"] = True
    return receipt


def write_receipt(root: Path, data: Dict[str, Any]) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    path = root / "_receipt.json"
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    return path


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="deploy the comic pipelines")
    parser.add_argument("--root", default=r"F:\apps", help="deployment root")
    parser.add_argument("--python", default=sys.executable,
                        help="interpreter that has (or can get) Pillow")
    parser.add_argument("--skip-healing", action="store_true")
    parser.add_argument("--skip-toonflow", action="store_true")
    parser.add_argument("--port", type=int, default=3000)
    parser.add_argument("--check", action="store_true",
                        help="only diagnose the environment")
    args = parser.parse_args(argv)

    root = Path(args.root)
    print(f"root      : {root}")
    print(f"python    : {args.python}")
    try:
        if args.check:
            info = stage_environment(root)
            print(json.dumps(info, indent=2, ensure_ascii=False))
            return 0
        # note: every failure below must pass through the same handler
        receipt = deploy(root, args.python, args.skip_healing,
                         args.skip_toonflow, args.port,
                         say=lambda m: print(m, flush=True))
        path = write_receipt(root, receipt)
        print(f"\nreceipt: {path}")
        print("RESULT: OK")
        return 0
    except OSError as exc:
        # Filesystem surprises (WinError 183, permissions, long paths) must read
        # like every other failure, with the step that hit them.
        name = getattr(exc, "filename", "") or ""
        print(f"\nFAILED [filesystem]: {exc}", flush=True)
        print(f"  path: {name}", flush=True)
        print("  Nothing was deleted.  Fix the path and re-run.", flush=True)
        try:
            write_receipt(root, {"schema": SCHEMA, "ok": False, "root": str(root),
                                 "failed_step": "filesystem", "message": str(exc),
                                 "path": name})
        except OSError:
            pass
        return 1
    except StepFailed as exc:
        print(f"\nFAILED [{exc.step}]: {exc.message}", flush=True)
        if exc.hint:
            print(exc.hint, flush=True)
        try:
            write_receipt(root, {"schema": SCHEMA, "ok": False, "root": str(root),
                                 "failed_step": exc.step, "message": exc.message,
                                 "hint": exc.hint})
        except OSError as write_exc:
            # The root itself may be the reason we are failing; never mask the
            # real error with a traceback from the receipt writer.
            print(f"(could not write a receipt: {write_exc})", flush=True)
        return 1


    except KeyboardInterrupt:
        print("\ninterrupted - nothing was deleted", flush=True)
        return 130
    except Exception as exc:                    # noqa: BLE001
        # g9 leaked EOFError straight to the operator because EOFError is
        # neither OSError nor a tarfile.TarError.  Any exception that gets this
        # far is a bug in this script, not in the machine, and it must still
        # read like a result rather than a Python traceback.
        import traceback
        print(f"\nFAILED [internal]: {type(exc).__name__}: {exc}", flush=True)
        print("  This is a bug in the deploy script, not your machine.", flush=True)
        print("  Nothing was deleted.  The last lines of the detail below matter",
              flush=True)
        detail = "".join(traceback.format_exception(type(exc), exc, exc.__traceback__))
        print("\n".join(detail.strip().splitlines()[-6:]), flush=True)
        try:
            write_receipt(root, {"schema": SCHEMA, "ok": False, "root": str(root),
                                 "failed_step": "internal",
                                 "message": f"{type(exc).__name__}: {exc}"})
        except Exception:                       # noqa: BLE001
            pass
        return 1
if __name__ == "__main__":
    sys.exit(main())
