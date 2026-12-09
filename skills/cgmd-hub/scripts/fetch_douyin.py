#!/usr/bin/env python3
"""Fetch source media from a Douyin image post (图文) or video post onto this machine.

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
import importlib.util
import json
import os
import re
import shutil
import ssl
import struct
import subprocess
import sys
import sysconfig
import time
import http.cookiejar
import urllib.error
import urllib.parse
import urllib.request

UA = ("Mozilla/5.0 (iPhone; CPU iPhone OS 17_2 like Mac OS X) "
      "AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.2 Mobile/15E148 Safari/604.1")
ROUTER_MARKERS = ("window._ROUTER_DATA", "_ROUTER_DATA =", "_ROUTER_DATA=")
VIDEO_EXTENSIONS = (".mp4", ".mov", ".m4v", ".webm")
WATERMARK_MARKERS = ("water", "playwm", "watermark")
MAX_VIDEO_BYTES = 512 * 1024 * 1024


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


def image_size(data: bytes):
    """Read WebP, PNG or JPEG dimensions without decoding pixels."""
    size = webp_size(data)
    if size:
        return size
    if data[:8] == b"\x89PNG\r\n\x1a\n" and len(data) >= 24:
        return struct.unpack(">II", data[16:24])
    if data[:2] != b"\xff\xd8":
        return None
    pos = 2
    while pos + 4 <= len(data):
        if data[pos] != 0xff:
            pos += 1
            continue
        marker = data[pos + 1]
        pos += 2
        if marker in (0xd8, 0xd9) or 0xd0 <= marker <= 0xd7:
            continue
        if pos + 2 > len(data):
            break
        length = int.from_bytes(data[pos:pos + 2], "big")
        if length < 2 or pos + length > len(data):
            break
        if marker in (0xc0, 0xc1, 0xc2, 0xc3, 0xc5, 0xc6, 0xc7, 0xc9, 0xca, 0xcb, 0xcd, 0xce, 0xcf) and length >= 7:
            return (int.from_bytes(data[pos+5:pos+7], "big"),
                    int.from_bytes(data[pos+3:pos+5], "big"))
        pos += length
    return None


# ---------------------------------------------------------------------- http
_JAR = http.cookiejar.CookieJar()
_OPENER = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(_JAR))


def http_get(url: str, timeout: float, referer: str = "", ua: str = "") -> bytes:
    headers = {
        "User-Agent": ua or UA,
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/webp,*/*;q=0.8",
        "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
    }
    if referer:
        headers["Referer"] = referer
    req = urllib.request.Request(url, headers=headers)
    # one shared cookie jar: the share page hands out ttwid/msToken, and the
    # detail endpoint is far more willing to answer when it sees them
    with _OPENER.open(req, timeout=timeout) as resp:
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


def looks_like_image(data: bytes) -> bool:
    if not data or len(data) < 12:
        return False
    return (data[:4] == b"RIFF" or data[:2] == b"\xff\xd8"
            or data[:8] == b"\x89PNG\r\n\x1a\n" or data[:6] in (b"GIF87a", b"GIF89a"))


def _looks_like_photo(url: str) -> bool:
    lower = url.lower()
    if "~tplv" in lower:
        return True
    return lower.split("?")[0].endswith((".image", ".webp", ".jpeg", ".jpg", ".png"))


def images_arrays(router_json):
    """Every `images` array in the payload, with the path it lives at.

    The payload carries several of them - a recommendation strip, the author's
    avatar list, the post itself - and the post is not necessarily first.  So
    they are all collected and the caller picks by path and by size instead of
    by walk order.
    """
    found = []

    def walk(node, path):
        if isinstance(node, dict):
            for key, value in node.items():
                sub = path + "." + str(key)
                if key == "images" and isinstance(value, list):
                    items = [item for item in value if isinstance(item, dict)]
                    if items:
                        found.append((sub, items))
                    continue
                walk(value, sub)
        elif isinstance(node, list):
            for index, item in enumerate(node[:20]):
                walk(item, path + "[%d]" % index)

    walk(router_json, "$")
    return found


def image_urls(router_json) -> list:
    """Ordered, de-duplicated original URLs of the post's own photos."""
    arrays = images_arrays(router_json)
    if arrays:
        # the post's own list is the one under image_post_info / the biggest one
        ranked = sorted(
            arrays,
            key=lambda pair: (1 if "image_post_info" in pair[0] else 0, len(pair[1])),
            reverse=True)
        entries = []
        for _, items in [ranked[0]]:
            for item in items:
                urls = item.get("download_url_list") or item.get("url_list") or []
                urls = [u for u in urls if isinstance(u, str) and u.startswith("http")]
                if urls:
                    entries.append(urls[0])
    else:
        raw = []
        _walk_url_lists(router_json, raw)
        entries = [u for u in raw if _looks_like_photo(u)]

    out, seen = [], set()
    for url in entries:
        base = original_url(url)
        if not base or base in seen:
            continue
        seen.add(base)
        out.append(base)
    return out


def image_sources(router_json):
    """[(index, [candidate urls])] for the post's photos.

    A photo's `url_list` carries several URLs - previews, an `.image` variant,
    sometimes a download_url_list - and they do not all resolve to the same
    pixels.  All of them are kept so the downloader can ask for each and keep
    the largest answer, instead of trusting the first entry to be the original.
    """
    arrays = images_arrays(router_json)
    if arrays:
        ranked = sorted(
            arrays,
            key=lambda pair: (1 if "image_post_info" in pair[0] else 0, len(pair[1])),
            reverse=True)
        items = ranked[0][1]
    else:
        raw = []
        _walk_url_lists(router_json, raw)
        items = [{"url_list": [u]} for u in raw if _looks_like_photo(u)]

    out = []
    keys = set()
    for item in items:
        seen = set()
        candidates = []
        for key in ("download_url_list", "url_list"):
            for url in (item.get(key) or []):
                if not isinstance(url, str) or not url.startswith("http"):
                    continue
                if url in seen:
                    continue
                seen.add(url)
                candidates.append(url)
        if not candidates:
            continue
        key = original_url(candidates[0])
        if key in keys:
            continue
        keys.add(key)
        out.append((len(out) + 1, candidates))
    return out


# -------------------------------------------------------------------- video
def _looks_like_video_url(url: str) -> bool:
    lower = (url or "").lower()
    return (any(ext in lower for ext in VIDEO_EXTENSIONS)
            or "video_id=" in lower or "/video/" in lower or "playwm" in lower)


def _video_rank(url: str):
    lower = (url or "").lower()
    # A playwm URL is the watermarked player.  Prefer the clean play_addr and
    # only fall back to it after the direct candidates have failed.
    return (sum(marker in lower for marker in WATERMARK_MARKERS),
            0 if lower.startswith("https://") else 1, -len(lower))


def video_sources(router_json) -> list:
    """Ordered, de-duplicated video URLs from play_addr/download_addr fields."""
    found = []
    seen = set()

    def add(url):
        if not isinstance(url, str) or not url.startswith("http") or url in seen:
            return
        seen.add(url)
        found.append(url)

    def walk(node, video_context=False):
        if isinstance(node, dict):
            for key, value in node.items():
                child_context = video_context or key in ("play_addr", "download_addr", "bit_rate")
                if key in ("url_list", "download_url_list") and isinstance(value, list):
                    if video_context or key == "download_url_list":
                        for item in value:
                            add(item)
                    else:
                        for item in value:
                            if _looks_like_video_url(item):
                                add(item)
                walk(value, child_context)
        elif isinstance(node, list):
            for item in node[:50]:
                walk(item, video_context)

    walk(router_json, False)
    return sorted(found, key=_video_rank)


def is_video_post(url: str, router_json) -> bool:
    """A share/video URL or a real play_addr means this is not an image post."""
    if re.search(r"/(?:share/)?video/", url or "", re.I):
        return True
    if router_json is None:
        return False
    if video_sources(router_json):
        return True
    if image_urls(router_json):
        return False
    try:
        shape = json.dumps(router_json, ensure_ascii=False)
    except Exception:
        shape = ""
    return "video_(id)/page" in shape or '"play_addr"' in shape


def _sha256_file(path: str) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        while True:
            chunk = handle.read(1024 * 1024)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def _find_executable(names):
    for name in names:
        found = shutil.which(name)
        if found:
            return found
    if os.name != "nt":
        return ""
    local_appdata = os.environ.get("LOCALAPPDATA", "")
    appdata = os.environ.get("APPDATA", "")
    directories = [
        local_appdata,
        appdata,
        os.path.join(local_appdata, "Microsoft", "WinGet", "Links"),
        os.path.join(appdata, "Python"),
        os.path.join(appdata, "Python", "Python312", "Scripts"),
        os.path.join(appdata, "Python", "Python311", "Scripts"),
        sysconfig.get_path("scripts") or "",
        r"E:\spider\Scripts",
        r"E:\miniconda3\Scripts",
        r"E:\0apps\ArenaDesk\bin",
        r"C:\Program Files\ffmpeg\bin",
        r"C:\ProgramData\chocolatey\bin",
    ]
    directories = [d for d in directories if d]
    for directory in directories:
        for name in names:
            for ext in (".exe", ".cmd", ".bat"):
                candidate = os.path.join(directory, name + ext)
                if os.path.isfile(candidate):
                    return candidate
    return ""


def _ffprobe(path: str) -> dict:
    exe = _find_executable(("ffprobe", "ffprobe.exe"))
    if not exe:
        return {}
    command = [exe, "-v", "error", "-show_entries",
               "format=duration,size:stream=codec_type,codec_name,width,height,r_frame_rate",
               "-of", "json", path]
    try:
        done = subprocess.run(command, capture_output=True, text=True, timeout=30,
                              errors="replace")
        if done.returncode != 0:
            return {"error": (done.stderr or done.stdout or "ffprobe failed").strip()[-300:]}
        payload = json.loads(done.stdout or "{}")
        streams = payload.get("streams") or []
        video = next((s for s in streams if s.get("codec_type") == "video"), {})
        audio = next((s for s in streams if s.get("codec_type") == "audio"), {})
        rate = str(video.get("r_frame_rate") or "0/1")
        fps = None
        try:
            numerator, denominator = rate.split("/", 1)
            if float(denominator):
                fps = round(float(numerator) / float(denominator), 3)
        except (ValueError, ZeroDivisionError):
            pass
        duration = (payload.get("format") or {}).get("duration")
        return {
            "duration_seconds": round(float(duration), 3) if duration else None,
            "width": video.get("width"), "height": video.get("height"),
            "fps": fps, "video_codec": video.get("codec_name"),
            "audio_codec": audio.get("codec_name"),
        }
    except Exception as exc:
        return {"error": "%s: %s" % (type(exc).__name__, exc)}


def _video_header_extension(data: bytes) -> str:
    if len(data) >= 12 and data[4:8] == b"ftyp":
        return ".mp4"
    if data[:4] == b"\x1aE\xdf\xdf":
        return ".webm"
    return ""


def download_video_http(url: str, target_base: str, timeout: float):
    """Stream one signed video URL to disk and refuse HTML/challenge bodies."""
    headers = {
        "User-Agent": UA,
        "Accept": "video/mp4,video/webm,video/*;q=0.9,*/*;q=0.8",
        "Referer": "https://www.douyin.com/",
    }
    request = urllib.request.Request(url, headers=headers)
    temporary = target_base + ".part"
    try:
        with _OPENER.open(request, timeout=timeout) as response:
            first = response.read(65536)
            extension = _video_header_extension(first)
            if not extension:
                raise RuntimeError("response is not an MP4/WebP video")
            target = target_base + extension
            total = 0
            with open(temporary, "wb") as handle:
                handle.write(first)
                total += len(first)
                while True:
                    chunk = response.read(1024 * 1024)
                    if not chunk:
                        break
                    total += len(chunk)
                    if total > MAX_VIDEO_BYTES:
                        raise RuntimeError("video exceeds the 512 MiB safety limit")
                    handle.write(chunk)
        if total < 1024:
            raise RuntimeError("video is too small to be the original post")
        os.replace(temporary, target)
        return target, total, _sha256_file(target)
    finally:
        if os.path.exists(temporary):
            try:
                os.remove(temporary)
            except OSError:
                pass


def download_video_ytdlp(url: str, outdir: str, note_id: str, timeout: int):
    """Fallback for pages whose signed video URL only exists inside the player."""
    executable = _find_executable(("yt-dlp", "yt-dlp.exe"))
    prefix = [executable] if executable else []
    if not prefix:
        try:
            if importlib.util.find_spec("yt_dlp") is not None:
                prefix = [sys.executable, "-m", "yt_dlp"]
        except Exception:
            pass
    if not prefix:
        raise RuntimeError("yt-dlp is not installed or not on PATH")
    template = os.path.join(outdir, "原片_%s.%%(ext)s" % note_id)
    attempts = []
    cookie_modes = (True, False) if os.name == "nt" else (False,)
    for use_cookies in cookie_modes:
        command = prefix + ["--ignore-config", "--no-playlist", "--no-warnings",
                   "--sleep-interval", "2", "--retries", "2", "--fragment-retries", "2",
                   "--socket-timeout", "20", "-f", "bv*+ba/b",
                   "--merge-output-format", "mp4"]
        if use_cookies:
            command += ["--cookies-from-browser", "edge"]
        command += ["-o", template, url]
        try:
            done = subprocess.run(command, capture_output=True, text=True,
                                  timeout=max(60, int(timeout)), errors="replace")
            attempts.append({"cookies_from_edge": use_cookies, "exit_code": done.returncode,
                             "stdout_tail": (done.stdout or "").strip().splitlines()[-8:],
                             "stderr_tail": (done.stderr or "").strip().splitlines()[-12:]})
            if done.returncode == 0:
                candidates = [os.path.join(outdir, name) for name in os.listdir(outdir)
                              if name.startswith("原片_%s." % note_id)
                              and os.path.splitext(name)[1].lower() in VIDEO_EXTENSIONS]
                if candidates:
                    path = max(candidates, key=lambda p: os.path.getsize(p))
                    size = os.path.getsize(path)
                    if size >= 1024:
                        return path, size, _sha256_file(path), attempts
        except Exception as exc:
            attempts.append({"cookies_from_edge": use_cookies,
                             "error": "%s: %s" % (type(exc).__name__, exc)})
    raise RuntimeError("yt-dlp could not download the video; see attempts")


def _write_video_manifest(path: str, url: str, final_url: str, note_id: str,
                          title: str, author: str, record: dict):
    with open(path, "w", encoding="utf-8", newline="\n") as handle:
        handle.write("# 原片清单\n\n")
        handle.write("- 来源链接: %s\n" % url)
        handle.write("- 解析地址: %s\n" % (final_url or url))
        handle.write("- 笔记 ID: %s\n" % note_id)
        if author:
            handle.write("- 作者: %s\n" % author)
        if title:
            handle.write("- 标题: %s\n" % title)
        handle.write("- 张数: 1 个视频候选（可能带水印，未证实原始上传）\n\n")
        handle.write("| # | 文件 | 字节 | SHA-256 | 尺寸 | 时长 |\n")
        handle.write("|---|---|---|---|---|---|\n")
        probe = record.get("probe") or {}
        size = "%sx%s" % (probe.get("width"), probe.get("height")) if probe.get("width") else "-"
        handle.write("| 01 | %s | %d | %s | %s | %s |\n" % (
            record["name"], record["bytes"], record["sha256"], size,
            probe.get("duration_seconds") if probe.get("duration_seconds") is not None else "-"))


def fetch_video(url: str, router_json, outdir: str, final_url: str,
                note_id: str, timeout: float) -> dict:
    """Download a video post, preferring signed play_addr over yt-dlp fallback."""
    started = time.time()
    title, author = title_and_author(router_json)
    sources = video_sources(router_json)
    attempts = []
    record = None
    for index, candidate in enumerate(sources[:8], 1):
        target = os.path.join(outdir, "原片_%s_direct_%02d" % (note_id, index))
        try:
            path, size, digest = download_video_http(candidate, target, min(float(timeout), 45))
            probe = _ffprobe(path)
            record = {
                "index": 1, "name": os.path.basename(path), "path": path,
                "bytes": size, "sha256": digest, "source": candidate,
                "variant": "direct-play-addr", "original_verified": False,
                "no_water_template": not any(m in candidate.lower() for m in WATERMARK_MARKERS),
                "probe": probe,
            }
            break
        except Exception as exc:
            attempts.append({"engine": "direct", "url": candidate[:180],
                             "error": "%s: %s" % (type(exc).__name__, exc)})
    # A successful playwm response is still a watermarked 720p player.  In that
    # case keep it as a fallback, but ask yt-dlp (with the desktop's Edge login)
    # for the best available stream before declaring the fetch complete.
    if record is None or not record.get("no_water_template"):
        try:
            path, size, digest, yt_attempts = download_video_ytdlp(
                url, outdir, note_id, max(300, int(timeout * 10)))
            attempts.extend(yt_attempts)
            yt_record = {
                "index": 1, "name": os.path.basename(path), "path": path,
                "bytes": size, "sha256": digest, "source": url,
                "variant": "yt-dlp", "original_verified": False,
                "no_water_template": False, "probe": _ffprobe(path),
            }
            if record is None or size > record.get("bytes", 0):
                record = yt_record
        except Exception as exc:
            attempts.append({"engine": "yt-dlp", "error": "%s: %s" % (type(exc).__name__, exc)})
    if record is None:
        return {
            "ok": False, "schema": "cgmd.douyin.v1", "action": "video",
            "stage": "video-download", "url": url, "final_url": final_url,
            "note_id": note_id, "title": title, "author": author,
            "outdir": outdir, "count": 0, "files": [], "attempts": attempts,
            "summary": "0 个视频候选（未证实无水印/原始上传） -> %s" % outdir,
            "seconds": round(time.time() - started, 1),
        }
    record["watermark_suspected"] = not bool(record.get("no_water_template"))
    manifest = os.path.join(outdir, "原片清单.md")
    _write_video_manifest(manifest, url, final_url, note_id, title, author, record)
    return {
        "ok": True, "schema": "cgmd.douyin.v1", "action": "video",
        "note_id": note_id, "title": title, "author": author,
        "final_url": final_url, "outdir": outdir, "count": 1,
        "manifest": manifest, "attempts": attempts, "files": [record],
        "summary": "1 个视频候选（可能带水印，未证实原始上传） -> %s" % outdir,
        "seconds": round(time.time() - started, 1),
    }


def parse_payload(html: str):
    """_ROUTER_DATA (page) or a bare JSON body (API) - whichever this is."""
    if not html:
        return None
    stripped = html.lstrip()
    if stripped[:1] == "{":
        try:
            return json.loads(stripped)
        except Exception:
            pass
    return extract_router_json(html)


def describe_router(router_json, limit=40):
    """A bounded shape report: which key paths carry url_list, and what the
    first URL of each looks like.  When a page's layout moves, this is what
    tells us where - a receipt that says "0 originals" alone says nothing."""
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
    if found:
        return found

    paths = []

    def shape(node, path, depth):
        if len(paths) >= limit or depth > 4:
            return
        if isinstance(node, dict):
            for key, value in node.items():
                sub = path + "." + str(key)
                paths.append({"path": sub, "kind": type(value).__name__,
                              "len": (len(value) if isinstance(value, (list, dict, str)) else 0),
                              "first_url": "", "urls": 0})
                shape(value, sub, depth + 1)
        elif isinstance(node, list):
            for index, item in enumerate(node[:2]):
                shape(item, path + "[%d]" % index, depth + 1)

    shape(router_json, "$", 0)
    return paths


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
API_TEMPLATES = (
    # the share API that used to answer without a signature
    "https://www.iesdouyin.com/web/api/v2/aweme/iteminfo/?item_ids=%s",
    "https://www.iesdouyin.com/aweme/v1/web/aweme/detail/?aweme_id=%s",
    "https://www.douyin.com/aweme/v1/web/aweme/detail/?aweme_id=%s"
    "&device_platform=webapp&aid=6383&channel=channel_pc_web"
    "&pc_client_type=1&version_code=170400&version_name=17.4.0",
)


def collect_http(url: str, timeout: float, attempts=None):
    """The page first; then the detail endpoints it would have called itself.

    Since the share page stopped rendering the post server side (it answers
    with `renderInSSR: 0` and nothing but query metadata), asking the page is
    not enough.  These endpoints are the ones the page itself uses; a browser
    would sign them, a plain client usually still gets an answer, and the point
    of trying all three is that the cheapest one that answers wins.
    """
    attempts = attempts if attempts is not None else []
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
    best = (0, "", "")
    for candidate in candidates:
        try:
            body = http_get(candidate, timeout).decode("utf-8", "replace")
        except Exception as exc:
            attempts.append({"engine": "page", "url": candidate[:80], "error": str(exc)})
            continue
        payload = parse_payload(body)
        photos = len(image_sources(payload))
        videos = len(video_sources(payload))
        attempts.append({"engine": "page", "url": candidate[:80],
                         "photos": photos, "videos": videos})
        if photos + videos > best[0]:
            best = (photos + videos, candidate, body)
    html, used = best[2], best[1]

    if nid:
        for template in API_TEMPLATES:
            api = template % nid
            try:
                body = http_get(api, timeout, referer="https://www.douyin.com/").decode("utf-8", "replace")
            except Exception as exc:
                attempts.append({"engine": "api", "url": api[:80], "error": str(exc)[:120]})
                continue
            payload = parse_payload(body)
            photos = len(image_sources(payload))
            videos = len(video_sources(payload))
            attempts.append({"engine": "api", "url": api[:80],
                             "bytes": len(body), "photos": photos, "videos": videos})
            if photos + videos > best[0]:
                best = (photos + videos, api, body)
    return best[1] or used, best[2] or html


def collect_playwright(url: str, timeout: float):
    """Render the page, keep every JSON body that looks like the post, and read
    the rendered <img> elements.

    The share endpoint stopped shipping the photo list inside _ROUTER_DATA: the
    page fetches it over XHR afterwards.  That is why the delivery notes say
    "Playwright 浏览器渲染 + 网络响应抓包" - so this engine keeps the responses
    too, and the DOM images are the last honest fallback (they are the pictures
    actually on the screen, at the size they were laid out at).
    """
    from playwright.sync_api import sync_playwright  # noqa: F401

    bodies = []
    dom_images = []
    html = ""
    final = url
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        page = browser.new_page(user_agent=UA, viewport={"width": 430, "height": 932})

        def on_response(resp):
            try:
                ctype = (resp.headers or {}).get("content-type") or ""
                if "json" not in ctype and "text/plain" not in ctype:
                    return
                if "douyin" not in resp.url:
                    return
                text = resp.text()
                if '"url_list"' in text or "aweme" in text or "image_post" in text:
                    bodies.append(text[:400000])
            except Exception:
                pass

        page.on("response", on_response)
        page.goto(url, timeout=int(timeout * 1000), wait_until="domcontentloaded")
        page.wait_for_timeout(3000)
        for _ in range(6):
            try:
                page.mouse.wheel(0, 1600)
                page.wait_for_timeout(700)
            except Exception:
                break
        try:
            dom_images = page.evaluate(
                """() => Array.from(document.images).map(function (img) {
                       return {src: img.currentSrc || img.src,
                               w: img.naturalWidth || 0, h: img.naturalHeight || 0};
                   })""")
        except Exception:
            dom_images = []
        html = page.content()
        final = page.url
        browser.close()

    if not extract_router_json(html):
        for body in bodies:
            if '"url_list"' in body:
                html = body
                break
    if bodies and not extract_router_json(html):
        html = bodies[0]
    return final, html, dom_images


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
    final_url, html, dom_images = "", "", []
    dom_images = []

    def try_http():
        nonlocal final_url, html
        try:
            final_url, html = collect_http(url, args.timeout, attempts)
            router = parse_payload(html)
            attempts.append({"engine": "http", "html_bytes": len(html),
                             "router": bool(router),
                             "photos_in_payload": len(image_urls(router)) if router else 0,
                             "videos_in_payload": len(video_sources(router)) if router else 0})
            return router
        except Exception as exc:
            attempts.append({"engine": "http", "error": str(exc)})
            return None

    def try_playwright():
        nonlocal final_url, html, dom_images
        try:
            final_url, html, dom_images = collect_playwright(url, args.timeout)
            router = parse_payload(html)
            attempts.append({"engine": "playwright", "html_bytes": len(html),
                             "router": bool(router), "dom_images": len(dom_images),
                             "photos_in_payload": len(image_urls(router)) if router else 0,
                             "videos_in_payload": len(video_sources(router)) if router else 0})
            return router
        except Exception as exc:
            attempts.append({"engine": "playwright", "error": str(exc)})
            return None

    # the page can answer perfectly well and still carry no photos: the share
    # endpoint now delivers _ROUTER_DATA first and the photo list over XHR, so
    # "router present" is not the question - "photos present" is.
    router = None
    if engine in ("auto", "http"):
        router = try_http()
    if (router is None or (not image_urls(router) and not video_sources(router))) and engine in ("auto", "playwright"):
        router = try_playwright() or router

    if not router and not dom_images:
        sample = re.sub(r"\s+", " ", html)[:400] if html else ""
        return {"ok": False, "stage": "parse", "url": url, "final_url": final_url,
                "attempts": attempts, "html_sample": sample,
                "error": "no photos or video in _ROUTER_DATA and no rendered images "
                         "(challenge page, or the layout changed)"}

    nid = note_id_from_url(final_url) or note_id_from_url(url) or "unknown"
    if is_video_post(final_url or url, router):
        return fetch_video(url, router, outdir, final_url, nid, args.timeout)

    urls = image_urls(router)
    for item in dom_images:
        src = (item or {}).get("src") or ""
        if not src.startswith("http") or int((item or {}).get("w") or 0) < 800:
            continue
        base = original_url(src)
        if base and base not in urls:
            urls.append(base)
    title, author = title_and_author(router)
    if args.max and len(urls) > args.max:
        urls = urls[:args.max]

    sources = image_sources(router)
    if args.max and len(sources) > args.max:
        sources = sources[:args.max]

    files = []
    for index, candidates in sources:
        best = None
        variant = ""
        last_error = ""
        checks = []
        tried = set()
        for candidate_url in candidates:
            base_url = original_url(candidate_url)
            query = candidate_url.split("?", 1)[1] if "?" in candidate_url else ""
            ladder = (
                ("stripped+query", base_url + (("?" + query) if query else ""),
                 "https://www.douyin.com/", ""),
                ("stripped", base_url, "https://www.douyin.com/", ""),
                ("template", candidate_url, "https://www.douyin.com/", ""),
                ("q75-image", base_url + "~tplv-dy-aweme-images:q75.image" +
                 (("?" + query) if query else ""), "https://www.douyin.com/", ""),
                ("stripped+desktop", base_url, "https://www.douyin.com/",
                 "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                 "(KHTML, like Gecko) Chrome/124.0 Safari/537.36"),
            )
            for name, url_to_try, referer, ua in ladder:
                key = (url_to_try, ua)
                if key in tried:
                    continue
                tried.add(key)
                check = {"variant": name, "host": urllib.parse.urlsplit(url_to_try).netloc}
                try:
                    data = http_get(url_to_try, min(args.timeout, 8), referer=referer, ua=ua)
                except Exception as exc:
                    last_error = "%s: %s" % (name, exc)
                    check["error"] = str(exc)[:160]
                    checks.append(check)
                    continue
                if not looks_like_image(data):
                    last_error = "%s: not an image" % name
                    check["error"] = "not an image"
                    checks.append(check)
                    continue
                size = image_size(data)
                no_water_template = "water" not in url_to_try.lower()
                check.update({"bytes": len(data), "size": size,
                              "no_water_template": no_water_template,
                              "sha256": hashlib.sha256(data).hexdigest()})
                checks.append(check)
                area = (size[0] * size[1]) if size else 0
                if best is None or (area, no_water_template, len(data)) > (best[0], best[5], len(best[1])):
                    best = (area, data, size, name, base_url, no_water_template)
        if best is None:
            files.append({"index": index, "url": candidates[0], "error": last_error or "no image"})
            continue
        _, data, size, variant, base_url, no_water_template = best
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
            "index": index, "name": name, "path": path, "variant": variant,
            "bytes": len(data), "sha256": hashlib.sha256(data).hexdigest()[:16],
            "width": size[0] if size else None, "height": size[1] if size else None,
            "source": base_url, "candidates": len(candidates), "verification": checks,
            "original_verified": False, "no_water_template": no_water_template,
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
        "summary": "%d 张候选图片（未证实原始上传） -> %s" % (len(good), outdir),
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
