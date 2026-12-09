#!/usr/bin/env python3
# fetch_douyin_original.py
#
# Fetch the ORIGINAL image set of a Douyin (抖音) 图文 / note share link from a
# GitHub Actions runner (unrestricted egress). The sandbox that drives this job
# cannot reach douyin.com or douyinpic.com, so the runner does the network work
# and commits the bytes back to the branch.
#
# Verified route (mirrors the working 小红书 relay on this repo):
#   L1  Resolve the short link (v.douyin.com/<code>/) one hop at a time; the
#       Location header carries the numeric aweme/note id.
#   L2  Read the note page www.douyin.com/note/<id>. The server-rendered HTML
#       embeds the signed image list (p3-pc-sign.douyinpic.com/...~tplv-dy-
#       aweme-images:q75.webp?x-expires=..&x-signature=..).
#   L3  Upgrade the template token q75 -> q75:q75.awebp is skipped: we instead
#       request the raw object (strip the ~tplv- template) to get ORIGINAL bytes,
#       with the -sign templated URL kept as fallback.
#   L4  Scan the router data (window._ROUTER_DATA / __INITIAL_STATE__) for
#       additional image objects in case the HTML preview is truncated.
#   L5  Playwright/Chromium fallback for a JS-only render, network responses
#       captured for any aweme detail payload that carries image_post_info.
#
# Everything is written to <out_dir>/ plus manifest.json (sha256, size, source
# URL). Diagnostics always land in <out_dir>/_debug/ so a failed run is
# inspectable by reading the committed files (Actions logs are not reachable
# from the driving sandbox).

import hashlib
import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/121.0.0.0 Safari/537.36")

MOBILE_UA = ("Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) "
             "AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.0 "
             "Mobile/15E148 Safari/604.1")

IMG_EXTS = (".jpg", ".jpeg", ".png", ".webp", ".heic", ".avif")
BAD_HOSTS = ("douyinstatic.com", "lf-static", "sf-static", "byteoversea",
             "volccdn", "toutiaoimg", "bdstatic")


def head(url, referer="https://www.douyin.com/", ua=UA, timeout=45, follow=True):
    """Return (code, headers, location) without downloading the body."""
    class _NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, req, fp, code, msg, headers, newurl):
            return None

    opener = urllib.request.build_opener() if follow else urllib.request.build_opener(_NoRedirect)
    req = urllib.request.Request(url, headers={
        "User-Agent": ua,
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
        "Accept-Encoding": "identity",
        "Referer": referer,
    })
    try:
        resp = opener.open(req, timeout=timeout)
        return resp.getcode(), dict(resp.headers), resp.geturl()
    except urllib.error.HTTPError as e:
        return e.code, dict(e.headers or {}), (e.headers or {}).get("Location")
    except Exception as exc:  # noqa: BLE001 - diagnostics, never crash the job
        sys.stderr.write("   head error %s: %s\n" % (url, exc))
        return 0, {}, None


def get(url, referer="https://www.douyin.com/", ua=UA, timeout=60):
    req = urllib.request.Request(url, headers={
        "User-Agent": ua,
        "Accept": "*/*",
        "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
        "Accept-Encoding": "identity",
        "Referer": referer,
    })
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.getcode(), resp.read()
    except urllib.error.HTTPError as e:
        return e.code, b""
    except Exception as exc:  # noqa: BLE001
        sys.stderr.write("   get error %s: %s\n" % (url, exc))
        return 0, b""


def looks_like_image(data):
    if not data or len(data) < 64:
        return False
    return (data[:3] == b"\xff\xd8\xff" or data[:8] == b"\x89PNG\r\n\x1a\n"
            or data[:4] == b"RIFF" and data[8:12] == b"WEBP"
            or data[4:12] == b"ftypheic" or data[4:12] == b"ftypavif")


def ext_for(data):
    if data[:3] == b"\xff\xd8\xff":
        return ".jpg"
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return ".png"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return ".webp"
    return ".bin"


def resolve_short_link(url):
    """Walk v.douyin.com redirects; return (final_url, aweme_id, chain)."""
    chain = [url]
    cur = url
    for _ in range(8):
        if re.search(r"douyin\.com/(?:note|video|share/\w+)/\d+", cur):
            break
        code, headers, loc = head(cur, follow=False)
        loc = loc or headers.get("Location")
        if not loc:
            break
        if loc.startswith("/"):
            loc = urllib.parse.urljoin(cur, loc)
        chain.append(loc)
        cur = loc
    m = re.search(r"/(?:note|video|share/(?:note|video))/(\d{10,})", cur)
    return cur, (m.group(1) if m else None), chain


IMG_URL_RE = re.compile(
    r"https?://[a-z0-9.\-]*douyinpic\.com/[^\s\"'\\<>()]+", re.I)


def extract_image_urls(html):
    """Ordered, de-duplicated image URLs straight from the note payload."""
    found = []
    seen = set()

    # The SSR payload keeps the per-image order in image_post_info.images[].url_list
    for raw in IMG_URL_RE.findall(html.replace("\\/", "/")):
        u = raw.replace("\\u002F", "/").replace("&amp;", "&").rstrip("\\,'\"]")
        if not u.lower().split("?")[0].endswith(IMG_EXTS):
            continue
        if any(b in u for b in BAD_HOSTS):
            continue
        if "obj/" in u:  # comment emoji / avatars live under /obj/
            continue
        key = u.split("?")[0]
        if key in seen:
            continue
        seen.add(key)
        found.append(u)
    return found


def original_variants(url):
    """Candidate URLs to try, most original first."""
    out = []
    parsed = urllib.parse.urlsplit(url)
    # Douyin image template: <object>~tplv-dy-aweme-images:q75.webp
    base = parsed.path.split("~")[0]
    if base:
        out.append(urllib.parse.urlunsplit(
            (parsed.scheme, parsed.netloc, base, parsed.query, "")))
    out.append(url)
    # q75 -> q90/larger render, still better than the preview token
    if ":q75" in url:
        out.append(url.replace(":q75", ":q100"))
    return out


def download_image(url, referer, tries):
    for cand in original_variants(url):
        if cand in tries:
            continue
        tries.append(cand)
        code, data = get(cand, referer=referer)
        if code == 200 and looks_like_image(data):
            return cand, data, code
        sys.stderr.write("   miss %s (code=%s bytes=%s)\n" % (cand[:120], code, len(data)))
    return None, b"", 0


def playwright_fallback(note_url, out_debug):
    """Last resort: real browser, capture image_post_info payloads."""
    try:
        from playwright.sync_api import sync_playwright
    except Exception as exc:  # noqa: BLE001
        return [], "playwright import failed: %s" % exc

    captured, html_dump = [], ""
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            page = browser.new_page(user_agent=UA, viewport={"width": 1440, "height": 2600})

            def on_response(resp):
                if "/aweme/detail" in resp.url or "note/detail" in resp.url:
                    try:
                        body = resp.text()
                        if "image_post_info" in body or "url_list" in body:
                            captured.append(body)
                    except Exception:  # noqa: BLE001
                        pass

            page.on("response", on_response)
            page.goto(note_url, wait_until="domcontentloaded", timeout=90000)
            page.wait_for_timeout(6000)
            for _ in range(6):
                page.mouse.wheel(0, 1400)
                page.wait_for_timeout(1200)
            html_dump = page.content()
            browser.close()
    except Exception as exc:  # noqa: BLE001
        return [], "playwright run failed: %s" % exc

    try:
        os.makedirs(out_debug, exist_ok=True)
        with open(os.path.join(out_debug, "playwright_dom.html"), "w", encoding="utf-8") as fh:
            fh.write(html_dump)
        for i, body in enumerate(captured):
            with open(os.path.join(out_debug, "playwright_resp_%02d.json" % i), "w",
                      encoding="utf-8") as fh:
                fh.write(body)
    except Exception:  # noqa: BLE001
        pass

    urls = extract_image_urls(html_dump)
    for body in captured:
        urls.extend(extract_image_urls(body))
    dedup, seen = [], set()
    for u in urls:
        k = u.split("?")[0]
        if k not in seen:
            seen.add(k)
            dedup.append(u)
    return dedup, "ok (%d captured payloads)" % len(captured)


def main():
    if len(sys.argv) < 3:
        sys.stderr.write("usage: fetch_douyin_original.py <share_url> <out_dir>\n")
        return 2
    share_url, out_dir = sys.argv[1], sys.argv[2]
    debug_dir = os.path.join(out_dir, "_debug")
    os.makedirs(debug_dir, exist_ok=True)

    log = []

    def note(msg):
        log.append(msg)
        sys.stderr.write(msg + "\n")

    note("share_url=%s" % share_url)
    final_url, aweme_id, chain = resolve_short_link(share_url)
    note("resolved=%s" % final_url)
    note("aweme_id=%s" % aweme_id)
    note("redirect_chain=%s" % json.dumps(chain, ensure_ascii=False))

    if not aweme_id:
        with open(os.path.join(debug_dir, "resolve.txt"), "w", encoding="utf-8") as fh:
            fh.write("\n".join(log))

    note_urls = []
    if aweme_id:
        note_urls = [
            "https://www.douyin.com/note/%s" % aweme_id,
            "https://www.douyin.com/video/%s" % aweme_id,
            "https://www.iesdouyin.com/share/note/%s/" % aweme_id,
            "https://www.iesdouyin.com/share/video/%s/" % aweme_id,
        ]
    elif final_url:
        note_urls = [final_url]

    image_urls = []
    page_ref = "https://www.douyin.com/"
    for cand in note_urls:
        code, data = get(cand, referer=page_ref, ua=MOBILE_UA if "iesdouyin" in cand else UA)
        note("page %s -> code=%s bytes=%s" % (cand, code, len(data)))
        if code == 200 and data:
            html = data.decode("utf-8", "replace").replace("\\/", "/")
            with open(os.path.join(debug_dir, "page_%s.html" %
                                   re.sub(r"\W+", "_", cand)[-40:]), "w",
                      encoding="utf-8") as fh:
                fh.write(html)
            got = extract_image_urls(html)
            note("  images from html: %d" % len(got))
            if len(got) > len(image_urls):
                image_urls = got
                page_ref = cand
        if len(image_urls) >= 9:
            break

    method = "html-ssr"
    if not image_urls:
        note("HTML route empty -> playwright fallback")
        image_urls, status = playwright_fallback(final_url or share_url, debug_dir)
        method = "playwright:%s" % status
        note("playwright images: %d" % len(image_urls))

    # Keep only the first URL per image object, preserving note order.
    ordered, seen = [], set()
    for u in image_urls:
        obj = re.sub(r"~tplv.*$", "", urllib.parse.urlsplit(u).path.rsplit("/", 1)[-1])
        if obj in seen:
            continue
        seen.add(obj)
        ordered.append(u)
    note("candidates=%d" % len(ordered))

    items, digest_seen = [], set()
    for idx, url in enumerate(ordered, 1):
        note("[%02d] %s" % (idx, url[:160]))
        tries = []
        used, data, code = download_image(url, page_ref, tries)
        if not data:
            items.append({"index": idx, "ok": False, "source": url,
                          "tried": tries, "error": "no image bytes"})
            continue
        sha = hashlib.sha256(data).hexdigest()
        if sha in digest_seen:
            note("    duplicate of an earlier image, skipped")
            continue
        digest_seen.add(sha)
        name = "原片_%02d%s" % (idx, ext_for(data))
        with open(os.path.join(out_dir, name), "wb") as fh:
            fh.write(data)
        items.append({
            "index": idx,
            "ok": True,
            "file": name,
            "bytes": len(data),
            "sha256": sha,
            "used_url": used,
            "source": url,
            "tried": tries,
        })
        note("    saved %s (%d bytes)" % (name, len(data)))

    ok = [it for it in items if it.get("ok")]
    manifest = {
        "share_url": share_url,
        "resolved_url": final_url,
        "aweme_id": aweme_id,
        "method": method,
        "image_count": len(ok),
        "images": items,
        "log": log,
    }
    with open(os.path.join(out_dir, "manifest.json"), "w", encoding="utf-8") as fh:
        json.dump(manifest, fh, ensure_ascii=False, indent=2)

    print(json.dumps({"image_count": len(ok), "method": method}, ensure_ascii=False))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
