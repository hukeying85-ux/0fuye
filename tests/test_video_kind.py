#!/usr/bin/env python3
"""The video job kind: same guard rails as the comic kind, no shell."""

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
WORKER = ROOT / "skills" / "cgmd-hub" / "runner" / "Invoke-CgmdMailbox.ps1"


@pytest.fixture(scope="module")
def worker_source():
    return WORKER.read_text(encoding="utf-8", errors="replace")


@pytest.fixture(scope="module")
def body(worker_source):
    start = worker_source.index("function Invoke-JobVideo {")
    end = worker_source.index("function Invoke-JobPipeline {")
    return worker_source[start:end]


def test_the_switch_table_has_a_video_arm(worker_source):
    arm = re.search(r"'video'\s*\{\s*return\s+Invoke-JobVideo", worker_source)
    assert arm, "the switch table has no video arm"
    assert "function Invoke-JobVideo {" in worker_source


def test_the_only_program_it_can_start_is_the_shipped_script(body):
    assert "deploy_video.py" in body
    assert "Invoke-Expression" not in body
    # no caller text reaches a command line: the script path is fixed, every
    # switch comes from a whitelist, and the path is validated
    assert "$known = @('auto', 'survey', 'install', 'render', 'animate')" in body
    assert "$dirPath -notmatch" in body
    assert "Get-ComicPython" in body


def test_every_number_is_clamped_before_it_reaches_the_command_line(body):
    for clamp in ("[math]::Max(8, [math]::Min(24, $frames))",
                  "[math]::Max(4, [math]::Min(30, $steps))",
                  "[math]::Max(256, [math]::Min(640, $size))",
                  "[math]::Max(6, [math]::Min(24, $fps))"):
        assert clamp in body, clamp


def test_a_prompt_cannot_smuggle_a_quote_or_a_newline_into_the_command(body):
    assert "$prompt -replace" in body
    assert "[\\r\\n\"]" in body            # the characters being stripped
    assert "$prompt.Length -gt 300" in body


def test_the_job_stops_before_the_runner_ceiling_so_a_receipt_exists(body):
    assert "--deadline-seconds" in body
    assert "$budget - $watch.Elapsed.TotalSeconds - 90" in body


def test_deferred_counts_as_progress_not_failure(body):
    assert "$waiting = @(Get-Property $receipt 'deferred' @())" in body
    assert "if ($waiting.Count -gt 0) { $status = 'ok' }" in body


def test_the_summary_comes_from_the_receipt_not_from_the_exit_code(body):
    # the 06:47 run exited 1 with a receipt full of detail and still reported
    # "video auto exit 1": the receipt was read with [] indexing, which a
    # ConvertFrom-Json object does not answer
    assert "$carried = [string](Get-Property $receipt 'summary' '')" in body
    assert "if ($carried) { $text = $carried }" in body


def test_the_clip_comes_back_inside_the_receipt(body):
    # the desk can only publish text, so the receipt is the transport
    assert "receipt   = $receipt" in body
    assert "--embed-max-bytes" in body


def test_animate_actually_hands_the_still_to_the_script(body):
    """The action was accepted before this, and then rendered from the prompt.

    A sticker job that silently ignores the sticker is worse than a refusal: it
    looks like the feature works.  The still has to reach the command line, with
    a shape that cannot escape the checkout.
    """
    assert "' --image '" in body
    assert "Get-Property $JobArgs 'image'" in body
    assert "--strength" in body
    assert "--format" in body
    assert "stickers/" in body, "repo-relative sticker paths must be allowed"
    assert "Contains('..')" in body, "a .. in the path must be refused"
    assert "animate needs args.image" in body


def test_animate_strength_is_clamped_and_format_is_whitelisted(body):
    assert "[math]::Max(0.2, [math]::Min(0.9, $strength))" in body
    assert "@('both', 'gif', 'mp4')" in body
