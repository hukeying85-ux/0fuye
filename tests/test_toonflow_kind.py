#!/usr/bin/env python3
"""The toonflow job kind: same guard rails as comic and video, no shell."""

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
WORKER = ROOT / "skills" / "cgmd-hub" / "runner" / "Invoke-CgmdMailbox.ps1"
SCRIPT = ROOT / "skills" / "cgmd-hub" / "scripts" / "deploy_toonflow.py"


@pytest.fixture(scope="module")
def worker_source():
    return WORKER.read_text(encoding="utf-8", errors="replace")


@pytest.fixture(scope="module")
def body(worker_source):
    start = worker_source.index("function Invoke-JobToonflow {")
    end = worker_source.index("function Invoke-JobPipeline {")
    return worker_source[start:end]


def test_the_switch_table_has_a_toonflow_arm(worker_source):
    arm = re.search(r"'toonflow'\s*\{\s*return\s+Invoke-JobToonflow", worker_source)
    assert arm, "the switch table has no toonflow arm"


def test_the_only_program_it_can_start_is_the_shipped_script(body):
    assert "deploy_toonflow.py" in body
    assert "Invoke-Expression" not in body
    assert "$known = @('auto', 'survey', 'install', 'start')" in body
    assert "$dirPath -notmatch" in body
    assert "Get-ComicPython" in body


def test_apps_and_work_are_pinned_to_a_drive_root(body):
    assert "F:\\apps\\Toonflow" in body
    assert "Split-Path -Parent $runRoot" in body


def test_the_job_stops_before_the_runner_ceiling_so_a_receipt_exists(body):
    assert "--deadline-seconds" in body
    assert "$budget - $watch.Elapsed.TotalSeconds - 90" in body


def test_deferred_counts_as_progress_not_failure(body):
    assert "$waiting = @(Get-Property $receipt 'deferred' @())" in body
    assert "if ($waiting.Count -gt 0) { $status = 'ok' }" in body


def test_the_script_never_starts_a_shell(tmp_path):
    source = SCRIPT.read_text(encoding="utf-8")
    assert "shell=True" not in source
    assert "os.system" not in source
    assert "Invoke-Expression" not in source
    # exactly the three programs this box may see
    for program in ('"git"', "bun", "start:server"):
        assert program.strip('"') in source
    assert re.search(r"subprocess\.Popen\(\[str\(bun\), \"run\", \"start:server\"\]", source)


def test_the_listening_port_must_prove_it_is_toonflow(tmp_path):
    source = SCRIPT.read_text(encoding="utf-8")
    assert '"toonflow" in lowered' in source
    assert "not Toonflow" in source
