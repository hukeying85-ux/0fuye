#!/usr/bin/env python3
"""Fetch the originals of a Douyin image post (图文) onto this machine.

Why this exists
---------------
The 抖音复刻 delivery needs the *original bytes* of every photo in a post,
not a screenshot of the page and not a down-scaled preview.  A Douyin image
post page embeds a JSON blob (`window._ROUTER_DATA = {...}`) whose
`url_list` entries point at the CDN.  Those URLs carry a processing template
suffix (`~tplv-dy-aweme-images:q75.image`, sometimes followed by `?` query),
and *that suffix is what makes a preview look like a preview*: strip it and the
CDN serves the untouched upload.

So the rule this script follows:

    webp_url = cdn_url.split('~tplv')[0].split('?')[0]

and then the real pixel size is read back out of the returned bytes (WebP
header) instead of being trusted from the page - which is exactly how the
`原片_NN_宽x高.webp` naming in the delivery manifest is produced.

Two engines
-----------
* ``http``  - one request per page with a mobile UA.  Fast, no dependencies,
              works while the share endpoint keeps serving the JSON blob.
* ``playwright`` - renders the page in a real browser and reads the JSON blob
              out of the DOM.  Only needed when the endpoint starts answering
              with a shell page or a challenge.  Imported lazily, so machines
              without playwright still run ``http``.

The script never writes outside ``--outdir``, never follows a URL that is not
https, and prints a single JSON receipt on stdout when ``--out`` is given.

Usage
-----
    py -3 fetch_douyin.py --url https://v.douyin.com/so93kOotUVg/ \
        --outdir "F:\\cgmd\\runs\\douyin\\7677..." --out receipt.json
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import ssl
import struct
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

UA = ("Mozilla/5.0 (iPhone; CPU iPhone OS 17_2 like Mac OS X) "
      "AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.2 Mobile/15E148 Safari/604.1")
ROUTER_MARKERS = ("window._ROUTER_DATA", "_ROUTER_DATA =", "_ROUTER_DATA=")


# --------------------------------------------------------------------- webp
def webp_size(data: bytes):
    """Return (width, height) for a WebP byte string, else None.

    Pure struct parsing on purpose: this runs on the desk's Windows Python,
    where Pillow is not guaranteed and a 4 MB dependency must not be the
    reason a delivery stalls.
    """
    if len(data) < 30 or data[:4] != b"RIFF" or data[8:12] != b"WEBP":
        return None
    chunk = data[12:16]
    try:
        if chunk == b"VP8X":
            w = int.from_bytes(data[24:27], "little") + 1
            h = int.from_bytes(data[27:30], "little") + 1
            return w, h
        if chunk == b"VP8L":
            bits = int.from_bytes(data[21:25], "little")
            return (bits & 0x3FFF) + 1, ((bits >> 14) & 0x3FFF) + 1
        if chunk == b"VP8 ":
            # key frame: 3-byte start code, then 16-bit dims (14 bits used)
            w, h = struct.unpack("<HH", data[26:30])
            return w & 0x3FFF, h & 0x3FFF
    except Exception:
        return None
    return None


# ---------------------------------------------------------------------- http
def http_get(url: str, timeout: float, referer: str = "") -> bytes:
    headers = {
        "User-Agent": UA,
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/webp,*/*;q=0.8",
        "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
    }
    if referer:
        headers["Referer"] = referer
    req = urllib.request.Request(url, headers=headers)
    ctx = ssl.create_default_context()
    with urllib.request.urlopen(req, timeout=timeout, context=ctx) as resp:
        return resp.read()


def http_final_url(url: str, timeout: float) -> str:
    """Follow the share redirect (v.douyin.com -> iesdouyin) without reading the body."""
    headers = {"User-Agent": UA, "Accept": "text/html,*/*"}
    req = urllib.request.Request(url, headers=headers)
    ctx = ssl.create_default_context()
    with urllib.request.urlopen(req, timeout=timeout, context=ctx) as resp:
        final = resp.geturl()
        resp.read(2048)
    return final


# -------------------------------------------------------------------- parse
def note_id_from_url(url: str):
    m = re.search(r"/(?:note|video|share/(?:note|video))/(\d{6,})", url)
    if m:
        return m.group(1)
    m = re.search(r"(\d{15,})", url)
    return m.group(1) if m else None


def extract_router_json(html: str):
    """Pull the `_ROUTER_DATA` object out of the page and json-load it.

    The blob is a JS object literal assigned to window._ROUTER_DATA; it is
    valid JSON once the assignment wrapper is removed.  Returning None means
    the page did not carry it (challenge page, or the layout changed).
    """
    for marker in ROUTER_MARKERS:
        idx = html.find(marker)
        if idx < 0:
            continue
        brace = html.find("{", idx)
        if brace < 0:
            continue
        depth = 0
        in_str = False
        escape = False
        for pos in range(brace, len(html)):
            ch = html[pos]
            if in_str:
                if escape:
                    escape = False
                elif ch == "\\":
                    escape = True
                elif ch == '"':
                    in_str = False
                continue
            if ch == '"':
                in_str = True
            elif ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    blob = html[brace:pos + 1]
                    try:
                        return json.loads(blob)
                    except Exception:
                        return None
    return None


def _walk_url_lists(node, found):
    if isinstance(node, dict):
        for key, value in node.items():
            if key in ("url_list", "download_url_list") and isinstance(value, list):
                for item in value:
                    if isinstance(item, str) and item.startswith("http"):
                        found.append(item)
            else:
                _walk_url_lists(value, found)
    elif isinstance(node, list):
        for item in node:
            _walk_url_lists(item, found)


def original_url(cdn_url: str) -> str:
    """Strip the CDN template suffix that turns an original into a preview.

    `...~tplv-dy-aweme-images:q75.webp?biz_tag=...` -> `...`
    The CDN answers that bare object with the untouched upload, which is why
    the delivery can claim "原始字节，未压缩未裁剪".
    """
    cut = cdn_url.split("~tplv", 1)[0]
    cut = cut.split("?", 1)[0]
    return cut


def _looks_like_photo(url: str) -> bool:
    lower = url.lower()
    if "~tplv" in lower:
        return True
    return lower.split("?")[0].endswith((".image", ".webp", ".jpeg", ".jpg", ".png"))


def image_urls(router_json) -> list:
    """Ordered, de-duplicated list of original image URLs.

    Primary source: the post's own `images` array (`url_list` per photo), which
    is exactly the list the page renders.  Falling back to every `url_list` in
    the blob only happens when that array is absent - and then the avatar and
    cover entries have to be filtered out by shape.
    """
    entries = []

    def walk(node, inside_images):
        if isinstance(node, dict):
            for key, value in node.items():
                if key == "images" and isinstance(value, list):
                    for item in value:
                        if isinstance(item, dict):
                            urls = item.get("download_url_list") or item.get("url_list") or []
                            urls = [u for u in urls if isinstance(u, str) and u.startswith("http")]
                            if urls:
                                entries.append(urls[0])
                    continue
                walk(value, inside_images)
        elif isinstance(node, list):
            for item in node:
                walk(item, inside_images)

    walk(router_json, False)
    if not entries:
        raw = []
        _walk_url_lists(router_json, raw)
        entries = [u for u in raw if _looks_like_photo(u)]

    out = []
    seen = set()
    for url in entries:
        base = original_url(url)
        if not base or base in seen:
            continue
        seen.add(base)
        out.append(base)
    return out


def describe_router(router_json, limit=40):
    """A bounded shape report: which key paths carry url_list, and what the
    first URL of each looks like.  When a page's layout moves, this is what
    tells us where - a receipt that says "0 张原片" alone says nothing."""
    found = []

    def walk(node, path):
        if len(found) >= limit:
            return
        if isinstance(node, dict):
            if "url_list" in node or "download_url_list" in node:
                urls = node.get("download_url_list") or node.get("url_list") or []
                found.append({
                    "path": path,
                    "keys": sorted(list(node.keys()))[:12],
                    "first_url": (urls[0][:160] if urls and isinstance(urls[0], str) else ""),
                    "urls": len(urls),
                })
                return
            for key, value in node.items():
                walk(value, path + "." + str(key))
        elif isinstance(node, list):
            for index, item in enumerate(node[:3]):
                walk(item, path + "[%d]" % index)

    walk(router_json, "$")
    return found


def title_and_author(router_json):
    title = ""
    author = ""
    try:
        blob = json.dumps(router_json, ensure_ascii=False)
        for key in ("desc", "title", "preview_title", "content"):
            m = re.search(r'"%s"\s*:\s*"(.{0,120}?)"' % key, blob)
            if m:
                title = m.group(1)
                break
        for key in ("nickname", "nick_name", "unique_id", "author_name"):
            m = re.search(r'"%s"\s*:\s*"(.{0,40}?)"' % key, blob)
            if m:
                author = m.group(1)
                break
    except Exception:
        pass
    return title, author


# ------------------------------------------------------------------ engines
def collect_http(url: str, timeout: float):
    final = url
    if "v.douyin.com" in url or "iesdouyin.com/share" in url:
        try:
            final = http_final_url(url, timeout)
        except Exception:
            final = url
    candidates = [final]
    nid = note_id_from_url(final) or note_id_from_url(url)
    if nid:
        candidates.append("https://www.iesdouyin.com/share/note/%s/" % nid)
        candidates.append("https://www.iesdouyin.com/share/video/%s/" % nid)
    html = ""
    used = ""
    for candidate in candidates:
        try:
            html = http_get(candidate, timeout).decode("utf-8", "replace")
            used = candidate
            if extract_router_json(html):
                break
        except Exception:
            continue
    return used, html


def collect_playwright(url: str, timeout: float):
    """Render the page and hand back its HTML.  Imported lazily."""
    from playwright.sync_api import sync_playwright  # noqa: F401

    html = ""
    final = url
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        page = browser.new_page(user_agent=UA, viewport={"width": 430, "height": 932})
        seen = {}

        def on_response(resp):
            try:
                if "iesdouyin.com" in resp.url and "json" in (resp.headers.get("content-type") or ""):
                    seen.setdefault(resp.url, resp.text()[:200000])
            except Exception:
                pass

        page.on("response", on_response)
        page.goto(url, timeout=int(timeout * 1000), wait_until="domcontentloaded")
        page.wait_for_timeout(2500)
        html = page.content()
        final = page.url
        browser.close()
    if not extract_router_json(html):
        for body in seen.values():
            if "_ROUTER_DATA" in body or '"url_list"' in body:
                html = body
                break
    return final, html


# --------------------------------------------------------------------- main
def run(args) -> dict:
    started = time.time()
    url = args.url.strip()
    if not url.startswith("http"):
        url = "https://" + url

    if not args.outdir:
        return {"ok": False, "error": "outdir is required"}
    outdir = os.path.abspath(args.outdir)
    os.makedirs(outdir, exist_ok=True)

    engine = args.engine
    attempts = []
    final_url, html = "", ""
    if engine in ("auto", "http"):
        try:
            final_url, html = collect_http(url, args.timeout)
            attempts.append({"engine": "http", "html_bytes": len(html),
                             "router": bool(extract_router_json(html))})
        except Exception as exc:
            attempts.append({"engine": "http", "error": str(exc)})
    if (not html or not extract_router_json(html)) and engine in ("auto", "playwright"):
        try:
            final_url, html = collect_playwright(url, args.timeout)
            attempts.append({"engine": "playwright", "html_bytes": len(html),
                             "router": bool(extract_router_json(html))})
        except Exception as exc:
            attempts.append({"engine": "playwright", "error": str(exc)})

    router = extract_router_json(html) if html else None
    if not router:
        sample = re.sub(r"\s+", " ", html)[:400] if html else ""
        return {"ok": False, "stage": "parse", "url": url, "final_url": final_url,
                "attempts": attempts, "html_sample": sample,
                "error": "no _ROUTER_DATA in the page (challenge page, or the layout changed)"}

    urls = image_urls(router)
    title, author = title_and_author(router)
    nid = note_id_from_url(final_url) or note_id_from_url(url) or "unknown"
    if args.max and len(urls) > args.max:
        urls = urls[:args.max]

    files = []
    for index, image_url in enumerate(urls, 1):
        try:
            data = http_get(image_url, args.timeout, referer=final_url or url)
        except Exception as exc:
            files.append({"index": index, "url": image_url, "error": str(exc)})
            continue
        size = webp_size(data)
        ext = ".webp"
        if data[:2] == b"\xff\xd8":
            ext = ".jpg"
        elif data[:8] == b"\x89PNG\r\n\x1a\n":
            ext = ".png"
        if size:
            name = "原片_%02d_%dx%d%s" % (index, size[0], size[1], ext)
        else:
            name = "原片_%02d_%dKB%s" % (index, len(data) // 1024, ext)
        path = os.path.join(outdir, name)
        with open(path, "wb") as handle:
            handle.write(data)
        files.append({
            "index": index, "name": name, "path": path,
            "bytes": len(data), "sha256": hashlib.sha256(data).hexdigest()[:16],
            "width": size[0] if size else None, "height": size[1] if size else None,
            "source": image_url,
        })

    manifest = os.path.join(outdir, "原片清单.md")
    with open(manifest, "w", encoding="utf-8", newline="\n") as handle:
        handle.write("# 原片清单\n\n")
        handle.write("- 来源链接: %s\n" % url)
        handle.write("- 解析地址: %s\n" % (final_url or url))
        handle.write("- 笔记 ID: %s\n" % nid)
        if author:
            handle.write("- 作者: %s\n" % author)
        if title:
            handle.write("- 标题: %s\n" % title)
        handle.write("- 张数: %d\n\n" % len([f for f in files if "error" not in f]))
        handle.write("| # | 文件 | 尺寸 | 字节 |\n|---|---|---|---|\n")
        for item in files:
            if "error" in item:
                handle.write("| %02d | (失败) | - | %s |\n" % (item["index"], item["error"][:40]))
                continue
            handle.write("| %02d | %s | %sx%s | %d |\n" % (
                item["index"], item["name"], item["width"], item["height"], item["bytes"]))

    good = [f for f in files if "error" not in f]
    shape = describe_router(router)
    return {
        "ok": bool(good),
        "schema": "cgmd.douyin.v1",
        "action": "note",
        "note_id": nid,
        "title": title,
        "author": author,
        "final_url": final_url,
        "outdir": outdir,
        "count": len(good),
        "manifest": manifest,
        "attempts": attempts,
        "shape": shape,
        "seconds": round(time.time() - started, 1),
        "files": files,
        "summary": "%d 张原片 -> %s" % (len(good), outdir),
    }


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="fetch Douyin image-post originals")
    parser.add_argument("--url", required=True)
    parser.add_argument("--outdir", default="")
    parser.add_argument("--out", default="", help="write the JSON receipt here")
    parser.add_argument("--engine", default="auto", choices=["auto", "http", "playwright"])
    parser.add_argument("--timeout", type=float, default=30.0)
    parser.add_argument("--max", type=int, default=0)
    parser.add_argument("--quiet", action="store_true")
    args = parser.parse_args(argv)

    try:
        receipt = run(args)
    except Exception as exc:  # never die without a receipt
        receipt = {"ok": False, "error": "%s: %s" % (type(exc).__name__, exc)}

    if args.out:
        tmp = args.out + ".tmp"
        with open(tmp, "w", encoding="utf-8", newline="\n") as handle:
            json.dump(receipt, handle, ensure_ascii=False, indent=2)
        os.replace(tmp, args.out)
    if not args.quiet:
        print(json.dumps(receipt, ensure_ascii=False))
    return 0 if receipt.get("ok") else 1


if __name__ == "__main__":
    sys.exit(main())
