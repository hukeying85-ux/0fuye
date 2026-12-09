"""The Douyin original-fetch step of a 抖音复刻 delivery.

Image posts must strip the CDN template suffix and read the real pixel size back
out of the bytes.  Video posts must keep a real play_addr payload even though it
has zero photos, download an MP4/WebM body, and never mistake a cover for the
video.  Neither path may claim an unverifiable watermark-free original.
"""

import json
import os
import struct
import sys

import pytest

SCRIPTS = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                       "skills", "cgmd-hub", "scripts")
if SCRIPTS not in sys.path:
    sys.path.insert(0, SCRIPTS)

import fetch_douyin as fd  # noqa: E402


def _vp8x(width, height):
    """Minimal RIFF/WEBP container with a VP8X header carrying real dims."""
    payload = b"VP8X" + struct.pack("<I", 10) + b"\x00\x00\x00\x00"
    payload += (width - 1).to_bytes(3, "little") + (height - 1).to_bytes(3, "little")
    body = b"WEBP" + payload
    return b"RIFF" + struct.pack("<I", len(body)) + body


NOTE_HTML = """<!doctype html><html><head><title>note</title></head><body>
<script>window._CATEGORY_DATA = {}</script>
<script>window._ROUTER_DATA = {
  "loaderData": {
    "note_(7677156289239059746)/page": {
      "videoInfoRes": {
        "item_list": [
          {
            "desc": "少女的心事是不融的雪 #胡桃 #原神",
            "author": {"nickname": "不吃苹果"},
            "images": [
              {"uri": "a", "url_list": [
                "https://p3.douyinpic.com/tos-cn-i-0813/AAA~tplv-dy-aweme-images:q75.webp?biz_tag=1&x=2"]},
              {"uri": "b", "url_list": [
                "https://p6.douyinpic.com/tos-cn-i-0813/BBB~tplv-dy-aweme-images:q75.webp"]},
              {"uri": "a", "url_list": [
                "https://p3.douyinpic.com/tos-cn-i-0813/AAA~tplv-dy-aweme-images:q75.webp?biz_tag=1"]}
            ],
            "video": {"cover": {"url_list": [
              "https://p3.douyinpic.com/obj/cover~tplv-dy-aweme-images:q75.jpeg"]}}
          }
        ]
      }
    }
  }
};</script>
</body></html>"""

VIDEO_HTML = """<!doctype html><html><body>
<script>window._ROUTER_DATA = {
  "loaderData": {
    "video_(7702027727570855346)/page": {
      "videoInfoRes": {
        "item_list": [{
          "desc": "Krea2本地部署教程",
          "author": {"nickname": "等我去洗个澡"},
          "images": [],
          "video": {
            "play_addr": {"url_list": [
              "https://v.douyinpic.com/playwm/AAA/",
              "https://v.douyinpic.com/tos-cn-i-0813/BBB"
            ]},
            "cover": {"url_list": [
              "https://p3.douyinpic.com/obj/cover~tplv-dy-aweme-images:q75.jpeg"
            ]}
          }
        }]
      }
    }
  }
};</script>
</body></html>"""


def test_a_webp_header_is_read_without_any_imaging_library():
    assert fd.webp_size(_vp8x(3296, 5888)) == (3296, 5888)
    assert fd.webp_size(b"not an image at all, definitely not") is None
    assert fd.webp_size(b"RIFF\0\0\0\0WEBP???") is None


def test_the_router_blob_is_cut_out_of_the_page():
    router = fd.extract_router_json(NOTE_HTML)
    assert router is not None
    assert "loaderData" in router


def test_a_missing_router_blob_is_not_a_crash():
    assert fd.extract_router_json("<html><body>challenge</body></html>") is None


def test_the_template_suffix_is_what_makes_a_preview():
    assert fd.original_url(
        "https://p3.douyinpic.com/tos-cn-i-0813/AAA~tplv-dy-aweme-images:q75.webp?biz_tag=1&x=2"
    ) == "https://p3.douyinpic.com/tos-cn-i-0813/AAA"


def test_images_keep_page_order_and_drop_duplicates():
    urls = fd.image_urls(fd.extract_router_json(NOTE_HTML))
    assert urls == [
        "https://p3.douyinpic.com/tos-cn-i-0813/AAA",
        "https://p6.douyinpic.com/tos-cn-i-0813/BBB",
    ]


def test_title_and_author_come_from_the_post_not_from_the_page_title():
    title, author = fd.title_and_author(fd.extract_router_json(NOTE_HTML))
    assert "少女的心事" in title
    assert author == "不吃苹果"


def test_video_sources_prefer_clean_play_addr_and_ignore_the_cover():
    router = fd.extract_router_json(VIDEO_HTML)
    assert fd.video_sources(router) == [
        "https://v.douyinpic.com/tos-cn-i-0813/BBB",
        "https://v.douyinpic.com/playwm/AAA/",
    ]
    assert fd.is_video_post("https://www.iesdouyin.com/share/video/7702027727570855346/", router)
    # An image post also carries a video.cover object; that cover is not a video.
    note_router = fd.extract_router_json(NOTE_HTML)
    assert fd.video_sources(note_router) == []
    assert not fd.is_video_post("https://www.iesdouyin.com/share/note/1/", note_router)


def test_collect_http_keeps_a_video_payload_even_without_photos(monkeypatch):
    monkeypatch.setattr(fd, "http_get", lambda url, timeout, referer="", ua="": VIDEO_HTML.encode("utf-8"))
    monkeypatch.setattr(fd, "http_final_url", lambda url, timeout:
                        "https://www.iesdouyin.com/share/video/7702027727570855346/")
    final, html = fd.collect_http("https://v.douyin.com/fsubHUc4TYA/", 5, [])
    assert "/share/video/" in final
    assert fd.video_sources(fd.parse_payload(html))


def test_fetching_a_video_writes_a_verified_mp4_candidate(tmp_path, monkeypatch):
    calls = []
    payload = b"\x00\x00\x00\x18ftypisom" + b"\x00" * 2048

    def fake_download(url, target_base, timeout):
        calls.append(url)
        path = target_base + ".mp4"
        with open(path, "wb") as handle:
            handle.write(payload)
        return path, len(payload), fd.hashlib.sha256(payload).hexdigest()

    monkeypatch.setattr(fd, "http_get", lambda url, timeout, referer="", ua="": VIDEO_HTML.encode("utf-8"))
    monkeypatch.setattr(fd, "http_final_url", lambda url, timeout:
                        "https://www.iesdouyin.com/share/video/7702027727570855346/")
    monkeypatch.setattr(fd, "download_video_http", fake_download)
    monkeypatch.setattr(fd, "_ffprobe", lambda path: {
        "duration_seconds": 12.5, "width": 1080, "height": 1920, "fps": 30.0,
        "video_codec": "h264", "audio_codec": "aac",
    })
    outdir = tmp_path / "out"
    args = type("A", (), {"url": "https://v.douyin.com/fsubHUc4TYA/", "outdir": str(outdir),
                          "engine": "http", "timeout": 5, "max": 0})()
    receipt = fd.run(args)

    assert receipt["ok"] is True
    assert receipt["action"] == "video"
    assert receipt["count"] == 1
    assert calls == ["https://v.douyinpic.com/tos-cn-i-0813/BBB"]
    assert receipt["files"][0]["probe"]["width"] == 1080
    assert receipt["files"][0]["original_verified"] is False
    assert "未证实原始上传" in receipt["summary"]
    assert (outdir / "原片清单.md").is_file()


def test_a_watermarked_direct_stream_still_tries_ytdlp(tmp_path, monkeypatch):
    direct = b"\x00\x00\x00\x18ftypisom" + b"\x00" * 1100
    better = b"\x00\x00\x00\x18ftypisom" + b"\x00" * 2200

    def fake_direct(url, target_base, timeout):
        path = target_base + ".mp4"
        with open(path, "wb") as handle:
            handle.write(direct)
        return path, len(direct), fd.hashlib.sha256(direct).hexdigest()

    def fake_ytdlp(url, outdir, note_id, timeout):
        path = os.path.join(outdir, "原片_%s.mp4" % note_id)
        with open(path, "wb") as handle:
            handle.write(better)
        return path, len(better), fd.hashlib.sha256(better).hexdigest(), []

    monkeypatch.setattr(fd, "http_get", lambda url, timeout, referer="", ua="": VIDEO_HTML.encode("utf-8"))
    monkeypatch.setattr(fd, "http_final_url", lambda url, timeout:
                        "https://www.iesdouyin.com/share/video/7702027727570855346/")
    monkeypatch.setattr(fd, "video_sources", lambda router: [
        "https://aweme.snssdk.com/aweme/v1/playwm/?video_id=AAA"
    ])
    monkeypatch.setattr(fd, "download_video_http", fake_direct)
    monkeypatch.setattr(fd, "download_video_ytdlp", fake_ytdlp)
    monkeypatch.setattr(fd, "_ffprobe", lambda path: {})
    outdir = tmp_path / "out"
    args = type("A", (), {"url": "https://v.douyin.com/fsubHUc4TYA/", "outdir": str(outdir),
                          "engine": "http", "timeout": 5, "max": 0})()
    receipt = fd.run(args)

    assert receipt["ok"] is True
    assert receipt["files"][0]["variant"] == "yt-dlp"
    assert receipt["files"][0]["bytes"] == len(better)
    assert receipt["files"][0]["watermark_suspected"] is True


def test_ytdlp_can_run_as_a_python_module_when_no_exe_is_on_path(tmp_path, monkeypatch):
    monkeypatch.setattr(fd, "_find_executable", lambda names: "")
    monkeypatch.setattr(fd.importlib.util, "find_spec", lambda name: object())
    payload = b"\x00\x00\x00\x18ftypisom" + b"\x00" * 2048

    def fake_run(command, **kwargs):
        assert command[:3] == [sys.executable, "-m", "yt_dlp"]
        path = tmp_path / "原片_7702027727570855346.mp4"
        path.write_bytes(payload)
        return type("R", (), {"returncode": 0, "stdout": "", "stderr": ""})()

    monkeypatch.setattr(fd.subprocess, "run", fake_run)
    path, size, digest, attempts = fd.download_video_ytdlp(
        "https://v.douyin.com/fsubHUc4TYA/", str(tmp_path), "7702027727570855346", 30)
    assert size == len(payload)
    assert digest == fd.hashlib.sha256(payload).hexdigest()
    assert attempts[0]["exit_code"] == 0


def test_fetching_writes_named_originals_and_a_manifest(tmp_path, monkeypatch):
    image = _vp8x(3296, 5888)
    calls = []

    def fake_get(url, timeout, referer="", ua=""):
        calls.append(url)
        if url.endswith(("/AAA", "/BBB")):
            return image
        return NOTE_HTML.encode("utf-8")

    monkeypatch.setattr(fd, "http_get", fake_get)
    monkeypatch.setattr(fd, "http_final_url",
                        lambda url, timeout: "https://www.iesdouyin.com/share/note/7677156289239059746/")

    outdir = tmp_path / "out"
    args = type("A", (), {"url": "https://v.douyin.com/so93kOotUVg/", "outdir": str(outdir),
                          "engine": "auto", "timeout": 5, "max": 0})()
    receipt = fd.run(args)

    assert receipt["ok"] is True
    assert receipt["count"] == 2
    names = sorted(os.listdir(outdir))
    assert "原片_01_3296x5888.webp" in names
    assert "原片_02_3296x5888.webp" in names
    assert "原片清单.md" in names
    manifest = (outdir / "原片清单.md").read_text(encoding="utf-8")
    assert "3296x5888" in manifest
    assert "不吃苹果" in manifest
    # the receipt says which rung of the download ladder actually worked
    assert receipt["files"][0]["variant"].startswith("stripped")


def test_a_challenge_page_fails_with_a_receipt_instead_of_a_traceback(tmp_path, monkeypatch):
    monkeypatch.setattr(fd, "http_get", lambda url, timeout, referer="", ua="": b"<html>verify</html>")
    monkeypatch.setattr(fd, "http_final_url", lambda url, timeout: url)
    args = type("A", (), {"url": "https://v.douyin.com/x/", "outdir": str(tmp_path / "o"),
                          "engine": "http", "timeout": 2, "max": 0})()
    receipt = fd.run(args)
    assert receipt["ok"] is False
    assert receipt["stage"] == "parse"


def test_the_mailbox_knows_the_douyin_kind_and_runs_only_that_script():
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    source = open(os.path.join(root, "skills", "cgmd-hub", "runner", "Invoke-CgmdMailbox.ps1"),
                  encoding="utf-8").read()
    assert "'douyin'    { return Invoke-JobDouyin" in source
    assert "fetch_douyin.py" in source
    # the URL is validated, never interpolated raw
    assert "url must be a plain http(s) link" in source
    # images land where the publish step already looks
    assert "results\\cgmd\\douyin" in source

    # Existing downloads need a bounded, explicit packaging escape hatch from
    # .gitignore; it must not become a generic arbitrary-path file API.
    assert "package_dir must be a yyyymmdd-HHMMSS directory name" in source
    assert "$packageRoot.StartsWith($douyinRoot" in source
    assert "Invoke-Git -Directory $RepoPath -GitArgs (@('add', '-f', '--')" in source
    assert "$totalBytes -gt 64MB" in source

    desk = open(os.path.join(root, "tools", "desk.py"), encoding="utf-8").read()
    assert '"douyin"' in desk


def test_the_browser_installer_has_its_own_receipt_and_a_mirror_ladder():
    """playwright reached the desk as 'No module named playwright' because the
    machine's pip.conf points at a mirror that does not carry it.  The installer
    is a separate script (deploy_comfy.py stays localhost-only) and records
    which index answered."""
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    source = open(os.path.join(root, "skills", "cgmd-hub", "scripts", "install_browser.py"),
                  encoding="utf-8").read()
    assert "https://pypi.org/simple" in source
    assert "playwright", source
    assert '"cgmd.browser.v1"' in source
    assert "from versions: none" in source  # the reason this exists, recorded

    ps = open(os.path.join(root, "skills", "cgmd-hub", "runner", "Invoke-CgmdMailbox.ps1"),
              encoding="utf-8").read()
    assert "'browser'   { return Invoke-JobBrowser" in ps
    assert "install_browser.py" in ps

    desk = open(os.path.join(root, "tools", "desk.py"), encoding="utf-8").read()
    assert '"browser"' in desk


def test_jpeg_and_png_dimensions():
    jpeg = b'\xff\xd8\xff\xc0\x00\x0b\x08\x06\x60\x05\xa0' + b'\x00' * 4
    assert fd.image_size(jpeg) == (1440, 1632)
    assert fd.image_size(b'\x89PNG\r\n\x1a\n' + b'\0'*8 + struct.pack('>II', 2541, 1440)) == (2541, 1440)
