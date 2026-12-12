#!/usr/bin/env python3
"""Install a driveable browser on this machine, and prove it drives.

Why a separate script
---------------------
deploy_comfy.py is deliberately confined to localhost (a test pins that): it
drives a local ComfyUI and nothing else.  Installing playwright is the opposite
kind of work - it reaches package indexes - so it lives here, on its own, with
its own receipt.

Why it is needed at all
-----------------------
A Douyin share page answers `renderInSSR: 0`: the post is rendered by the
browser *after* load, and the photo URLs only appear in the network responses.
That is exactly what the delivery notes describe as "Playwright 浏览器渲染 +
网络响应抓包".  On 2026-12-08 the desk's pip.conf pointed at a mirror that
answered "from versions: none" for playwright, so the install failed and looked
like a missing dependency - hence the index ladder below, and hence the receipt
recording which index actually answered.

Usage
-----
    py -3 install_browser.py --out receipt.json
    py -3 install_browser.py --check-only --out receipt.json
"""

from __future__ import annotations

import argparse
import importlib
import json
import os
import subprocess
import sys
import time

INDEXES = (
    ("(default)", ""),
    ("pypi.org", "https://pypi.org/simple"),
    ("aliyun", "https://mirrors.aliyun.com/pypi/simple"),
    ("tuna", "https://pypi.tuna.tsinghua.edu.cn/simple"),
)


def run(command, timeout=1800, env=None):
    started = time.time()
    merged = None
    if env:
        merged = dict(os.environ)
        merged.update(env)
    try:
        done = subprocess.run(command, capture_output=True, text=True,
                              timeout=timeout, errors="replace", env=merged)
        code, out, err = done.returncode, done.stdout or "", done.stderr or ""
    except Exception as exc:
        code, out, err = 1, "", "%s: %s" % (type(exc).__name__, exc)
    return {
        "command": command,
        "exit_code": code,
        "seconds": round(time.time() - started, 1),
        "stdout_tail": (out.strip().splitlines() or [""])[-4:],
        "stderr_tail": (err.strip().splitlines() or [""])[-8:],
    }


def have(module: str) -> bool:
    try:
        importlib.invalidate_caches()
        importlib.import_module(module)
        return True
    except Exception:
        return False


def install_playwright(items, log):
    if have("playwright"):
        items.append({"command": ["import", "playwright"], "exit_code": 0,
                      "stdout_tail": ["already installed"], "index": "(cached)"})
        return True
    for name, index in INDEXES:
        command = [sys.executable, "-m", "pip", "install", "--disable-pip-version-check",
                   "--no-input", "playwright"]
        if index:
            command += ["--index-url", index]
        step = run(command, timeout=900)
        step["index"] = name
        items.append(step)
        if step["exit_code"] == 0 and have("playwright"):
            return True
    return False


# The browser build itself comes from a CDN that is slow or blocked from some
# Chinese networks (2026-12-08: the download died mid-flight and the launch then
# reported "Executable doesn't exist"), so the install is retried against the
# npmmirror copies before giving up.
BROWSER_HOSTS = (
    ("default", {}),
    ("npmmirror", {"PLAYWRIGHT_DOWNLOAD_HOST": "https://cdn.npmmirror.com/binaries/playwright"}),
    ("npmmirror-legacy", {"PLAYWRIGHT_DOWNLOAD_HOST": "https://npmmirror.com/mirrors/playwright"}),
)


def install_browser_binary(items):
    last = None
    for name, env in BROWSER_HOSTS:
        for target in ("chromium", "chromium-headless-shell"):
            step = run([sys.executable, "-m", "playwright", "install", target],
                       timeout=1800, env=env)
            step["host"] = name
            step["target"] = target
            items.append(step)
            last = step
            if step["exit_code"] == 0:
                return step
    return last


def verify():
    """Launch chromium against about:blank.  A version string or an exception."""
    try:
        from playwright.sync_api import sync_playwright
        with sync_playwright() as pw:
            browser = pw.chromium.launch(headless=True)
            page = browser.new_page()
            page.goto("about:blank")
            version = browser.version
            browser.close()
        return version, ""
    except Exception as exc:
        return "", "%s: %s" % (type(exc).__name__, exc)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="install and verify playwright chromium")
    parser.add_argument("--out", default="")
    parser.add_argument("--check-only", dest="check_only", action="store_true")
    parser.add_argument("--quiet", action="store_true")
    args = parser.parse_args(argv)

    items = []
    log = (lambda message: None) if args.quiet else print
    started = time.time()

    if args.check_only:
        version, error = verify()
        receipt = {
            "schema": "cgmd.browser.v1", "action": "browser", "mode": "check",
            "ok": bool(version), "version": version, "error": error,
            "installed": have("playwright"),
            "summary": ("browser: chromium %s ready" % version) if version
                       else ("browser: %s" % (error or "playwright missing")),
        }
    else:
        log("installing playwright ...")
        installed = install_playwright(items, log)
        if installed:
            log("installing chromium ...")
            items.append(install_browser_binary(items))
        version, error = verify() if installed else ("", "playwright not installed")
        ok = installed and bool(version)
        receipt = {
            "schema": "cgmd.browser.v1", "action": "browser", "mode": "install",
            "ok": ok, "version": version, "error": error, "items": items,
            "python": sys.executable,
            "seconds": round(time.time() - started, 1),
            "summary": ("browser: chromium %s ready" % version) if ok
                       else ("browser: %s" % (error or "install failed")),
        }

    if args.out:
        tmp = args.out + ".tmp"
        with open(tmp, "w", encoding="utf-8", newline="\n") as handle:
            json.dump(receipt, handle, ensure_ascii=False, indent=2)
        os.replace(tmp, args.out)
    if not args.quiet:
        print(json.dumps(receipt, ensure_ascii=False, indent=1)[:4000])
    return 0 if receipt["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
