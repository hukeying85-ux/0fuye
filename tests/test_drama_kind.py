#!/usr/bin/env python3
"""The drama job kind: local only, no shell, clamped numbers."""

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
WORKER = ROOT / "skills" / "cgmd-hub" / "runner" / "Invoke-CgmdMailbox.ps1"
SCRIPT = ROOT / "skills" / "cgmd-hub" / "scripts" / "render_drama.py"


@pytest.fixture(scope="module")
def worker_source():
    return WORKER.read_text(encoding="utf-8", errors="replace")


@pytest.fixture(scope="module")
def body(worker_source):
    return worker_source[worker_source.index("function Invoke-JobDrama {"):
                         worker_source.index("function Invoke-JobPipeline {")]


def test_the_switch_table_has_a_drama_arm(worker_source):
    assert re.search(r"'drama'\s*\{\s*return\s+Invoke-JobDrama", worker_source)


def test_the_only_program_it_can_start_is_the_shipped_script(body):
    assert "render_drama.py" in body
    assert "Invoke-Expression" not in body
    assert "$known = @('auto', 'survey', 'install', 'render', 'embed')" in body
    assert "drama: invalid mp4 path" in body
    assert ".mp4$" in body
    assert "Get-ComicPython" in body


def test_the_numbers_are_clamped(body):
    assert "[math]::Max(4, [math]::Min(30, $steps))" in body
    assert "[math]::Max(0, [math]::Min(2147483647, $seed))" in body


def test_the_job_stops_before_the_runner_ceiling(body):
    assert "$budget - $watch.Elapsed.TotalSeconds - 90" in body
    assert "--deadline-seconds" in body


def test_deferred_is_progress(body):
    assert "if ($waiting.Count -gt 0) { $status = 'ok' }" in body


def test_the_worker_offers_the_wallpaper_action(worker_source):
    body = worker_source[worker_source.index("function Invoke-JobComfy {"):
                         worker_source.index("function Invoke-JobDrama {")]
    assert "'wallpaper'" in body


def test_the_script_downloads_only_weights_and_packages():
    source = SCRIPT.read_text(encoding="utf-8")
    urls = set(re.findall(r"https?://[^\s\"'<>]+", source))
    offline = ("http://127.0.0.1", "https://github.com", "https://pypi.org/simple",
               "https://mirrors.aliyun.com/pypi", "https://mirrors.tuna.tsinghua.edu.cn/pypi",
               "https://huggingface.co/rhasspy/piper-voices")
    assert all(url.startswith(offline) for url in urls), urls
    for forbidden in ("api.openai", "fal.ai", "replicate", "anthropic", "edge-tts"):
        assert forbidden not in source
