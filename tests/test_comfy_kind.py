#!/usr/bin/env python3
"""The comfy job kind: local only, no shell, every value clamped."""

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
WORKER = ROOT / "skills" / "cgmd-hub" / "runner" / "Invoke-CgmdMailbox.ps1"
SCRIPT = ROOT / "skills" / "cgmd-hub" / "scripts" / "deploy_comfy.py"


@pytest.fixture(scope="module")
def worker_source():
    return WORKER.read_text(encoding="utf-8", errors="replace")


@pytest.fixture(scope="module")
def body(worker_source):
    return worker_source[worker_source.index("function Invoke-JobComfy {"):
                         worker_source.index("function Invoke-JobPipeline {")]


def test_the_switch_table_has_a_comfy_arm(worker_source):
    assert re.search(r"'comfy'\s*\{\s*return\s+Invoke-JobComfy", worker_source)


def test_the_only_program_it_can_start_is_the_shipped_script(body):
    assert "deploy_comfy.py" in body
    assert "Invoke-Expression" not in body
    assert ("$known = @('auto', 'survey', 'install', 'start', 'restart', 'image', "
            "'wallpaper', 'embed', 'drive_stage', 'video4k', 'wan_video', 'scene', 'ipadapter')") in body
    assert "Get-ComicPython" in body


def test_every_number_is_clamped_before_it_reaches_the_command_line(body):
    assert "[math]::Max(384, [math]::Min(768, $size))" in body
    assert "[math]::Max(4, [math]::Min(30, $steps))" in body
    assert "[math]::Max(0, [math]::Min(2147483647, $seed))" in body


def test_a_prompt_cannot_smuggle_a_quote_or_a_newline_in(body):
    assert "$prompt -replace" in body
    assert "[\\r\\n\"]" in body
    assert "$prompt.Length -gt 400" in body
    assert "$negative.Length -gt 300" in body


def test_the_weights_folder_is_never_created_by_the_job(body):
    # the model root must exist already: mkdir on it would hide a wrong path
    assert "foreach ($dir in @($rundir, $workRoot, $appsRoot))" in body
    assert "modelRoot)" not in body.split("foreach ($dir in")[1][:120]


def test_the_job_stops_before_the_runner_ceiling(body):
    assert "--deadline-seconds" in body
    assert "$budget - $watch.Elapsed.TotalSeconds - 90" in body


def test_deferred_is_progress(body):
    assert "if ($waiting.Count -gt 0) { $status = 'ok' }" in body


def test_wan_motion_prompts_can_be_loaded_from_a_bounded_repo_spec(body):
    assert "Get-Property $JobArgs 'prompt_path'" in body
    assert 'results/cgmd/krea2/specs/' in body
    assert "Get-Property $promptDoc 'prompt'" in body
    assert "Get-Property $promptDoc 'negative'" in body


def test_drive_stage_is_bounded_and_never_claims_cloud_verification(body):
    assert "if ($action -eq 'drive_stage')" in body
    assert 'F:\\cgmd\\runs' in body
    assert '--expected-sha256' in body
    assert '--expected-bytes' in body
    assert 'latest:west_' in body


def test_the_script_only_ever_talks_to_localhost():
    """Local inference only: the one fetch is the source, the rest is 127.0.0.1.

    pip mirrors appear as fallbacks (they serve packages, not pictures); no
    inference host - no api.openai, no fal, no replicate - may ever be named.
    """
    source = SCRIPT.read_text(encoding="utf-8")
    urls = set(re.findall(r"https?://[^\s\"'<>]+", source))
    offline = ("http://127.0.0.1", "https://github.com", "https://pypi.org/simple",
               "https://mirrors.aliyun.com/pypi", "https://mirrors.tuna.tsinghua.edu.cn/pypi",
               # weights are files, not services: SDXL and the 4x upscaler
               "https://huggingface.co/stabilityai/stable-diffusion-xl-base-1.0",
               "https://huggingface.co/lokCX/4x-Ultrasharp",
               # the same two files on the mirror: one connection dies after a
               # few MB, so a second host doubles the chance of finishing
               "https://huggingface.co/h94/IP-Adapter",
               "https://hf-mirror.com/h94/IP-Adapter")
    assert all(url.startswith(offline) for url in urls), urls
    for forbidden in ("api.openai", "fal.ai", "replicate", "anthropic", "stability.ai",
                      "huggingface.co/spaces"):
        assert forbidden not in source
