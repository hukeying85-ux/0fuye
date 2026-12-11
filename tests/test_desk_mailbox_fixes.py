"""Regression tests for cross-branch desktop mailbox & unstick fixes."""

import os
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MAILBOX_PS1 = os.path.join(ROOT, "skills", "cgmd-hub", "runner", "Invoke-CgmdMailbox.ps1")
POLL_PS1 = os.path.join(ROOT, "skills", "cgmd-hub", "runner", "Invoke-CgmdPoll.ps1")
WATCHDOG_PS1 = os.path.join(ROOT, "skills", "cgmd-hub", "runner", "Invoke-CgmdWatchdog.ps1")
UNSTICK_PS1 = os.path.join(ROOT, "skills", "cgmd-hub", "runner", "Invoke-CgmdUnstick.ps1")


def _read(path):
    return open(path, encoding="utf-8").read()


def test_peer_repos_does_not_overwrite_script_ref_parameter():
    source = _read(MAILBOX_PS1)
    start = source.index("function Get-PeerRepos")
    end = source.index("function Fetch-PeerRef")
    block = source[start:end]
    assert "$peerRef = [string]$Ref" in block
    assert "$ref =" not in block.lower().replace("$peerref =", "")


def test_peer_fetch_uses_shallow_filtered_fetch_and_low_speed_timeout():
    source = _read(MAILBOX_PS1)
    assert "function Invoke-GitStdoutUtf8" in source
    assert "[System.Text.Encoding]::UTF8" in source
    assert "--filter=blob:limit=" in source
    assert "http.lowSpeedTime=" in source
    assert "peer-refs.json" in source
    assert "peer-rotation.json" in source
    assert "peer_cycle_seconds" in source
    assert "Invoke-GitStdoutUtf8 -Directory $RepoPath -GitArgs @('show'" in source


def test_poll_pid_cleanup_checks_owner_and_watchdog_clears_orphans_quickly():
    poll = _read(POLL_PS1)
    assert "$ownerPid -ne $PID" in poll
    assert "if ($null -ne $script:Lock) {\n        Clear-PollPid" in poll or "Clear-PollPid" in poll
    watchdog = _read(WATCHDOG_PS1)
    assert "[int]$OrphanMinutes = 2" in watchdog
    assert "((-not $alive) -and $age -ge $OrphanMinutes)" in watchdog
    assert os.path.isfile(UNSTICK_PS1)


def test_desk_client_lists_all_worker_kinds_and_prints_matrix_by_default(tmp_path):
    sys.path.insert(0, ROOT)
    import tools.desk as desk  # noqa: E402

    assert "comfy" in desk.KINDS
    assert "toonflow" in desk.KINDS

    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "--quiet"], cwd=str(repo), check=True)
    out = subprocess.check_output(
        [sys.executable, os.path.join(ROOT, "tools", "desk.py"),
         "--repo", str(repo), "matrix", "--no-fetch"],
        text=True,
    )
    assert "| branch | head | client | worker | arena/* scan | queued | desk |" in out
